"""HTTP endpoints of the agent engine: event protocol v1 over Server-Sent Events (ROADMAP 6.3).

POST   /api/v1/agent                                 start a turn; the response is its event stream
POST   /api/v1/agent/{message_id}/cancel             stop the turn
POST   /api/v1/agent/{message_id}/steer              add a message before the next model request;
                                                     {"queued": false} means send it as a new message
POST   /api/v1/agent/{message_id}/approvals/{id}     approve or decline a step: {"approved", "scope"};
                                                     the answer names the decision
GET    /api/v1/agent/{message_id}/tasks              the turn's background tasks (video), also after
                                                     the turn ended; `done` once its step shows the result
GET    /api/v1/agent/protocol                        event types, JSON schema and the tool list
GET    /api/v1/conversations                         stored conversations, most recent first
GET    /api/v1/conversations/{conversation_id}       one conversation with its steps, approvals,
                                                     citations and artifacts
DELETE /api/v1/conversations/{conversation_id}

The `message_id` and `conversation_id` come from the turn's `message.start` event. Turns are
stored in SQLite (storage/) as they stream. Approvals given "for this session" last for the
conversation while the backend runs; they are not stored. A video that is still rendering when its turn ends is
followed by `VideoTasks` (agent/local_tools.py), which this router starts and stops with the app.

The Agent model is a DashScope model or a model on the local Ollama server, as the settings choose.
A local model gets `local_registry`: the same tools without DashScope's built-in ones. Both search the
web and read pages with the tools of agent/web_search.py, which send the work to DashScope. A local
model's tokens cost nothing.
"""
from __future__ import annotations

import asyncio
import logging
import mimetypes
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import anyio
import httpx
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .events import EVENT_TYPES, PROTOCOL_VERSION, encode_sse, event_schema
from .local_tools import VideoTasks
from .pricing import ModelPrice, price_for
from .tools import Attachment, ToolRegistry, ToolSpec, default_registry

logger = logging.getLogger(__name__)

MAX_CONVERSATIONS = 200
MAX_FILES = 20
LOCAL_PRICE = ModelPrice(Decimal(0), Decimal(0))
"""A model on this computer: its tokens are free; paid tools still count."""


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
    """From the first turn's `message.start`. Tools approved under the 'once' policy and permissions
    given "for this session" carry over within a conversation."""


class SteerRequest(BaseModel):
    text: str = Field(min_length=1, max_length=8000)


class ApprovalDecision(BaseModel):
    approved: bool
    scope: Literal['always', 'session'] | None = None
    """One of the event's `choices`, for a request that offers them."""


@dataclass
class _Conversation:
    """What carries over between the turns of a conversation while the backend runs."""

    approved_tools: set[str] = field(default_factory=set)
    """Tools approved under the 'once' policy."""
    session_state: dict[str, Any] = field(default_factory=dict)
    """`ToolContext.session_state`, such as the folders allowed for this session."""


def agent_router(
    runtime: Callable[[str], Mapping[str, Any]],
    file_store: Mapping[str, Mapping[str, Any]],
    *,
    instructions: str | None = None,
    registry: ToolRegistry | None = None,
    local_registry: ToolRegistry | None = None,
    model_factory: Callable[[Mapping[str, Any]], Any] | None = None,
    log: Any = None,
    budget: Callable[[], Mapping[str, Any]] | None = None,
    inspect_local: Callable[[Mapping[str, Any]], Awaitable[list[str]]] | None = None,
    video_tasks: VideoTasks | None = None,
) -> APIRouter:
    """`runtime` is Configuration.runtime; `file_store` is the upload index in main.py.

    `registry` holds the tools for DashScope models and `local_registry` those for local models
    (by default `registry` without DashScope's built-in tools). `log` (storage.AgentLog) stores the
    turns; `budget` returns the cost caps from the settings, {'turn_cost_cap': CNY,
    'daily_cost_cap': CNY}, where 0 means no cap. `inspect_local` returns what a local model can do
    (Ollama's /api/show capabilities); tests replace it. `video_tasks` follows the videos that turns
    stopped waiting for; it resumes when the app starts and pauses when it stops.
    """
    registry = registry or default_registry()
    local_registry = local_registry or ToolRegistry(tool for tool in registry if tool.native is None)
    inspect_local = inspect_local or ollama_capabilities

    @asynccontextmanager
    async def lifespan(app: Any) -> AsyncIterator[None]:
        if video_tasks is not None:
            _safely(video_tasks.resume)
        try:
            yield
        finally:
            if video_tasks is not None:
                await video_tasks.close()

    router = APIRouter(prefix='/api/v1/agent', lifespan=lifespan)
    turns: dict[str, Any] = {}
    conversations: OrderedDict[str, _Conversation] = OrderedDict()

    def active(message_id: str) -> Any:
        turn = turns.get(message_id)
        if turn is None:
            raise HTTPException(404, '这条回复已结束或不存在')
        return turn

    def conversation(conversation_id: str) -> _Conversation:
        if conversation_id in conversations:
            conversations.move_to_end(conversation_id)
        state = conversations.setdefault(conversation_id, _Conversation())
        while len(conversations) > MAX_CONVERSATIONS:
            conversations.popitem(last=False)
        return state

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
        route = dict(runtime('agent'))
        local = route.get('provider') == 'ollama'
        tools = _select_tools(local_registry if local else registry, req.tools, attachments,
                              cloud_registry=registry if local else None)
        thinking = req.thinking
        if local:
            capabilities = await inspect_local(route)
            _check_local_model(route.get('model'), capabilities, tools)
            if capabilities and 'vision' not in capabilities:
                images = []  # The model still sees the file list, so it can read the image with OCR.
            route['can_think'] = not capabilities or 'thinking' in capabilities
            thinking = thinking and route['can_think']
        elif not route.get('api_key'):
            raise HTTPException(400, '未配置 API Key，请在设置中填写')
        model = (model_factory or engine.build_model)(route)
        conversation_id = req.conversation_id or f'conv_{uuid.uuid4().hex}'
        carried = conversation(conversation_id)
        turn = engine.Turn(model, prompt, images=images, attachments=attachments, history=history, tools=tools,
                           instructions=_dated(instructions), thinking=thinking, lang=req.lang, limits=limits(engine),
                           price=LOCAL_PRICE if local else price_for(route.get('model')),
                           approved_tools=carried.approved_tools, session_state=carried.session_state,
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
                if video_tasks is not None:
                    _safely(lambda: video_tasks.settle(turn.message_id))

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
    async def decide_approval(message_id: str, approval_id: str, req: ApprovalDecision) -> dict[str, Any]:
        """The answer's `decision` is 'declined', 'once', 'session' or 'always'. "Always" is saved
        before the answer; if saving fails, the decision is 'session'."""
        try:
            decision = active(message_id).decide(approval_id, req.approved, req.scope)
        except ValueError as exc:
            raise HTTPException(400, '这项审批不提供所选的允许方式') from exc
        if decision is None:
            raise HTTPException(404, '没有等待处理的审批')
        if log is not None:
            _safely(lambda: log.approval_decided(message_id, approval_id, req.approved))
        return {'ok': True, 'decision': decision}

    @router.get('/{message_id}/tasks')
    async def turn_tasks(message_id: str) -> dict[str, Any]:
        """For a page that lost the turn's stream: it reloaded, or the backend restarted."""
        return {'tasks': await asyncio.to_thread(log.message_tasks, message_id) if log is not None else []}

    @router.get('/protocol')
    async def protocol(lang: Literal['zh-CN', 'en-US'] = 'zh-CN') -> dict[str, Any]:
        tools = [{'name': tool.name, 'label': tool.label(lang), 'title': tool.title(lang), 'risk': tool.risk,
                  'approval': tool.approval, 'default': tool.default, 'needs_image': tool.needs_image,
                  'needs_document': tool.needs_document, 'requires': list(tool.requires),
                  'local': local_registry.get(tool.name) is not None} for tool in registry]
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


async def ollama_capabilities(route: Mapping[str, Any]) -> list[str]:
    """What a local model can do ('completion', 'tools', 'vision', 'thinking'), from Ollama's /api/show.
    An empty list means Ollama did not say."""
    model = route.get('model')
    try:
        async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
            response = await client.post(str(route.get('base_url') or '').rstrip('/') + '/api/show', json={'model': model})
    except httpx.HTTPError as exc:
        raise HTTPException(502, '无法连接本机 Ollama，请确认 Ollama 正在运行') from exc
    if response.status_code == 404:
        raise HTTPException(400, f'Ollama 中没有模型 {model}，请先下载，或在设置中更换 Agent 模型')
    if response.status_code >= 400:
        raise HTTPException(502, f'Ollama 返回 HTTP {response.status_code}，请检查 Ollama 是否正常运行')
    try:
        capabilities = response.json().get('capabilities')
    except (ValueError, AttributeError):
        return []
    return [str(item) for item in capabilities] if isinstance(capabilities, list) else []


def _dated(instructions: str | None) -> str:
    """The instructions with today's date. Models do not know it; without it a small local model
    guessed one when it answered about "today"."""
    note = f'今天是 {datetime.now().astimezone().date().isoformat()}。'
    return f'{instructions}\n\n{note}' if instructions else note


def _check_local_model(model: Any, capabilities: list[str], tools: list[ToolSpec]) -> None:
    if not capabilities:
        return
    if 'completion' not in capabilities:
        raise HTTPException(400, f'{model} 不是对话模型，不能用作 Agent；请在设置中更换')
    if tools and 'tools' not in capabilities:
        raise HTTPException(400, f'本机模型 {model} 不支持工具调用，不能用作 Agent；请换用支持工具调用的模型，例如 qwen3.5')


def _select_tools(registry: ToolRegistry, names: list[str] | None, attachments: list[Attachment], *,
                  cloud_registry: ToolRegistry | None = None) -> list[ToolSpec]:
    """The turn's tools. `cloud_registry` is given for a local model, to name the tools it cannot use."""
    if cloud_registry is not None and names:
        unavailable = [name for name in names if registry.get(name) is None and cloud_registry.get(name) is not None]
        if unavailable:
            titles = '、'.join(cloud_registry.get(name).title('zh-CN') for name in unavailable)  # type: ignore[union-attr]
            raise HTTPException(400, f'本机模型不能使用：{titles}。请换用其他工具，或在设置中把 Agent 改为百炼模型')
    try:
        return registry.select(names, has_image=any(item.kind == 'image' for item in attachments),
                               has_document=any(item.kind == 'document' for item in attachments))
    except KeyError as exc:
        raise HTTPException(400, f'未知工具：{exc.args[0]}') from exc
    except ValueError as exc:
        raise HTTPException(400, '所选工具需要先上传文档' if exc.args[0] == 'document' else '所选工具需要先上传图片') from exc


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


def _upload_url(path: Path) -> str:
    """main.py serves the upload folder at /uploads."""
    return '/uploads/' + quote(path.name)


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
            attachments.append(Attachment(file_id, meta['filename'], 'image', url=_upload_url(meta['path'])))
        elif meta['type'] == 'text':
            attachments.append(Attachment(file_id, meta['filename'], 'document', url=_upload_url(meta['path'])))
        else:
            raise HTTPException(400, 'Agent 暂不支持视频附件')
    return attachments, images
