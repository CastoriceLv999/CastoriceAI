"""HTTP endpoints of the agent engine: event protocol v1 over Server-Sent Events (ROADMAP 6.3).

POST   /api/v1/agent                                 start a turn; the response is its event stream
POST   /api/v1/agent/{message_id}/cancel             stop the turn
POST   /api/v1/agent/{message_id}/steer              add a message before the next model request;
                                                     {"queued": false} means send it as a new message
POST   /api/v1/agent/{message_id}/approvals/{id}     approve or decline a step
GET    /api/v1/agent/protocol                        event types, JSON schema and the tool list
GET    /api/v1/conversations                         stored conversations, most recent first
GET    /api/v1/conversations/{conversation_id}       one conversation with its steps, approvals,
                                                     citations and artifacts
DELETE /api/v1/conversations/{conversation_id}

The `message_id` and `conversation_id` come from the turn's `message.start` event. Turns are
stored in SQLite (storage/) as they stream.
"""
from __future__ import annotations

import asyncio
import logging
import mimetypes
import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

import anyio
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .events import EVENT_TYPES, PROTOCOL_VERSION, encode_sse, event_schema
from .pricing import price_for
from .tools import Attachment, ToolRegistry, default_registry

logger = logging.getLogger(__name__)

MAX_CONVERSATIONS = 200
MAX_FILES = 20


class TurnRequest(BaseModel):
    messages: list[dict[str, Any]] = Field(min_length=1)
    """The conversation so far, as {'role': 'user' | 'assistant', 'content': str}; the last one is the user's."""
    files: list[str] = Field(default_factory=list, max_length=MAX_FILES)
    """Uploaded file ids. Images go to the model with the last message; documents can be searched
    with `search_documents`."""
    tools: list[str] | None = None
    """Tool names to offer; `None` offers the default set, `[]` none."""
    thinking: bool = True
    lang: Literal['zh-CN', 'en-US'] = 'zh-CN'
    conversation_id: str | None = Field(default=None, max_length=100)
    """From the first turn's `message.start`. 'once' approvals carry over within a conversation."""


class SteerRequest(BaseModel):
    text: str = Field(min_length=1, max_length=8000)


class ApprovalDecision(BaseModel):
    approved: bool


def agent_router(
    runtime: Callable[[str], Mapping[str, Any]],
    file_store: Mapping[str, Mapping[str, Any]],
    *,
    instructions: str | None = None,
    registry: ToolRegistry | None = None,
    model_factory: Callable[[Mapping[str, Any]], Any] | None = None,
    log: Any = None,
    budget: Callable[[], Mapping[str, Any]] | None = None,
) -> APIRouter:
    """`runtime` is Configuration.runtime; `file_store` is the upload index in main.py.

    `log` (storage.AgentLog) stores the turns; `budget` returns the cost caps from the settings,
    {'turn_cost_cap': CNY, 'daily_cost_cap': CNY}, where 0 means no cap.
    """
    registry = registry or default_registry()
    router = APIRouter(prefix='/api/v1/agent')
    turns: dict[str, Any] = {}
    approved_tools: OrderedDict[str, set[str]] = OrderedDict()

    def active(message_id: str) -> Any:
        turn = turns.get(message_id)
        if turn is None:
            raise HTTPException(404, '这条回复已结束或不存在')
        return turn

    def conversation_approvals(conversation_id: str) -> set[str]:
        if conversation_id in approved_tools:
            approved_tools.move_to_end(conversation_id)
        approved = approved_tools.setdefault(conversation_id, set())
        while len(approved_tools) > MAX_CONVERSATIONS:
            approved_tools.popitem(last=False)
        return approved

    def limits(engine: Any) -> Any:
        caps = budget() if budget else {}
        spent_today = Decimal(0)
        if log is not None and _cap(caps, 'daily_cost_cap') is not None:
            midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
            spent_today = log.spent_since(midnight.timestamp())
        return engine.TurnLimits(turn_cost_cap=_cap(caps, 'turn_cost_cap'), daily_cost_cap=_cap(caps, 'daily_cost_cap'),
                                 spent_today=spent_today)

    @router.post('')
    async def start_turn(req: TurnRequest) -> StreamingResponse:
        engine = await asyncio.to_thread(_load_engine)
        prompt, history = _split_messages(req.messages)
        attachments, images = _load_files(req.files, file_store)
        try:
            tools = registry.select(req.tools, has_image=bool(images),
                                    has_document=any(item.kind == 'document' for item in attachments))
        except KeyError as exc:
            raise HTTPException(400, f'未知工具：{exc.args[0]}') from exc
        except ValueError as exc:
            raise HTTPException(400, '所选工具需要先上传文档' if exc.args[0] == 'document' else '所选工具需要先上传图片') from exc
        route = runtime('agent')
        if not route.get('api_key'):
            raise HTTPException(400, '未配置 API Key，请在设置中填写')
        model = (model_factory or engine.build_model)(route)
        conversation_id = req.conversation_id or f'conv_{uuid.uuid4().hex}'
        turn = engine.Turn(model, prompt, images=images, attachments=attachments, history=history, tools=tools,
                           instructions=instructions, thinking=req.thinking, lang=req.lang, limits=limits(engine),
                           price=price_for(route.get('model')), approved_tools=conversation_approvals(conversation_id),
                           conversation_id=conversation_id)
        record = _safely(lambda: log.start_turn(conversation_id=conversation_id, message_id=turn.message_id, prompt=prompt,
                                                files=[item.file_id for item in attachments], model=route.get('model'))) if log else None

        async def stream():
            turns[turn.message_id] = turn
            events = turn.events()
            try:
                async for event in events:
                    if record is not None:
                        _safely(lambda: record.record(event))
                    yield encode_sse(event)
            finally:
                turns.pop(turn.message_id, None)
                # If the client went away mid-turn, stop the model and the tools and store what arrived.
                turn.cancel()
                if record is not None:
                    _safely(record.close)
                # Starlette may have cancelled this task; the shield lets Pydantic AI clean up.
                with anyio.move_on_after(5, shield=True):
                    await events.aclose()

        return StreamingResponse(stream(), media_type='text/event-stream',
                                 headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

    @router.post('/{message_id}/cancel')
    async def cancel_turn(message_id: str) -> dict[str, bool]:
        active(message_id).cancel()
        return {'ok': True}

    @router.post('/{message_id}/steer')
    async def steer_turn(message_id: str, req: SteerRequest) -> dict[str, bool]:
        return {'queued': active(message_id).steer(req.text)}

    @router.post('/{message_id}/approvals/{approval_id}')
    async def decide_approval(message_id: str, approval_id: str, req: ApprovalDecision) -> dict[str, bool]:
        if not active(message_id).decide(approval_id, req.approved):
            raise HTTPException(404, '没有等待处理的审批')
        if log is not None:
            _safely(lambda: log.approval_decided(message_id, approval_id, req.approved))
        return {'ok': True}

    @router.get('/protocol')
    async def protocol(lang: Literal['zh-CN', 'en-US'] = 'zh-CN') -> dict[str, Any]:
        tools = [{'name': tool.name, 'label': tool.label(lang), 'title': tool.title(lang), 'risk': tool.risk,
                  'approval': tool.approval, 'default': tool.default, 'needs_image': tool.needs_image,
                  'needs_document': tool.needs_document, 'requires': list(tool.requires)} for tool in registry]
        return {'version': PROTOCOL_VERSION, 'events': list(EVENT_TYPES), 'schema': event_schema(), 'tools': tools}

    return router


def conversations_router(log: Any) -> APIRouter:
    """Read and delete the conversations that `log` (storage.AgentLog) stored."""
    router = APIRouter(prefix='/api/v1/conversations')

    @router.get('')
    async def list_conversations(limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)) -> dict[str, Any]:
        return {'conversations': await asyncio.to_thread(log.conversations, limit, offset)}

    @router.get('/{conversation_id}')
    async def read_conversation(conversation_id: str) -> dict[str, Any]:
        conversation = await asyncio.to_thread(log.conversation, conversation_id)
        if conversation is None:
            raise HTTPException(404, '会话不存在')
        return conversation

    @router.delete('/{conversation_id}')
    async def delete_conversation(conversation_id: str) -> dict[str, bool]:
        if not await asyncio.to_thread(log.delete_conversation, conversation_id):
            raise HTTPException(404, '会话不存在')
        return {'ok': True}

    return router


def _load_engine() -> Any:
    # Pydantic AI takes about 2 s to import. It loads on the first turn, in a worker thread so the
    # event loop keeps serving other requests. A plain import keeps PyInstaller aware of the module.
    from . import engine
    return engine


def _safely(action: Callable[[], Any]) -> Any:
    """Storage problems are logged; they never break the turn the user is waiting for."""
    try:
        return action()
    except Exception:
        logger.exception('Could not store the agent turn')
        return None


def _cap(caps: Mapping[str, Any], key: str) -> Decimal | None:
    value = caps.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return Decimal(str(value))


def _split_messages(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    conversation = [message for message in messages
                    if message.get('role') in ('user', 'assistant') and isinstance(message.get('content'), str)]
    if not conversation or conversation[-1]['role'] != 'user' or not conversation[-1]['content'].strip():
        raise HTTPException(400, '请输入用户消息')
    return conversation[-1]['content'], conversation[:-1]


def _load_files(file_ids: list[str], file_store: Mapping[str, Mapping[str, Any]]
                ) -> tuple[list[Attachment], list[tuple[bytes, str]]]:
    """The turn's attachments; images also as bytes for the model."""
    attachments, images = [], []
    for file_id in dict.fromkeys(file_ids):
        meta = file_store.get(file_id)
        if not meta or not meta['path'].is_file():
            raise HTTPException(404, '附件不存在，请重新上传')
        if meta['type'] == 'image':
            media_type = mimetypes.guess_type(str(meta['path']))[0] or 'image/png'
            images.append((meta['path'].read_bytes(), media_type))
            attachments.append(Attachment(file_id, meta['filename'], 'image'))
        elif meta['type'] == 'text':
            attachments.append(Attachment(file_id, meta['filename'], 'document'))
        else:
            raise HTTPException(400, 'Agent 暂不支持视频附件')
    return attachments, images
