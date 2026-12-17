"""One agent turn (ROADMAP section 6.1), run on Pydantic AI (decision D6).

`Turn.events()` runs the loop and yields event protocol v1 events (agent/events.py). The model
streams text and reasoning, and each tool call becomes a step. The loop repeats until the model
answers or one of these controls stops it:

- Steps: at most `max_steps` model requests. The last request has no tools and tells the model to
  answer, so the turn ends with an answer rather than an error.
- Tool timeout: a function tool still running after `tool_timeout` seconds has failed.
- Failures: a failed tool's error goes back to the model as the tool's result. If the same tool
  fails a second time in a row, the turn ends with an `error` event that names the tool and the
  reason. Built-in tools that DashScope reports as failed count the same way.
- Budget: the turn stops before a model request once its cost has reached `turn_cost_cap`, or the
  day's cost has reached `daily_cost_cap`. Token costs count when the model's prices are known
  (agent/pricing.py); a paid function tool counts its cost estimate once it succeeds, and does not
  run at all if the estimate exceeds what the caps leave. A tool that reports what it actually
  spent (`ToolContext.charge`, such as the web search of a local model) counts that instead.
- Cancellation: `cancel()` stops the model stream and pending tools.
- Steering: `steer(text)` adds a user message to the next model request. If the model has just
  answered, the message starts one more request. Once no request can follow (the last step is
  running, or the turn is ending), `steer()` returns False and the message should be sent as a new turn.
- Approval: a tool whose policy asks first emits `approval.required` and waits for `decide()`. A
  function tool can also ask while it runs (`ToolContext.approve()`), such as before it opens a folder
  the user has not granted; its timeout stops while the user decides. Such a request may offer wider
  choices than "approve": "always" (the tool saves the permission) and "session" (it lasts for the
  conversation, in `ToolContext.session_state`). A declined step is not a failure.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError
from pydantic_ai import Agent, CustomEvent, RunContext, Tool
from pydantic_ai.capabilities import AbstractCapability, NativeTool
from pydantic_ai.exceptions import (
    ModelAPIError,
    ModelHTTPError,
    ModelRetry,
    RunCancelled,
    ToolFailed,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
)
from pydantic_ai.messages import (
    BinaryContent,
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    InstructionPart,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    NativeToolCallPart,
    NativeToolReturnPart,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    ThinkingPart,
    ThinkingPartDelta,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import Model, ModelRequestContext
from pydantic_ai.usage import RequestUsage, UsageLimits
from pydantic_core import to_jsonable_python

from providers.dashscope_responses import DEFAULT_BASE_URL, DashScopeBuiltinTool, DashScopeResponsesModel
from providers.ollama_responses import DEFAULT_OLLAMA_URL, OllamaResponsesModel

from . import events as ev
from .text import language, text
from .pricing import ModelPrice, money
from .tools import Attachment, CostEstimate, Rendered, Source, ToolDeclined, ToolSpec

logger = logging.getLogger(__name__)

MAX_REASON_LENGTH = 300
MAX_SUMMARY_ARGUMENTS = 500
MAX_APPROVAL_SUMMARY = 2000
"""For the text a tool shows on its own approval card, which can name two paths."""
CHOICES = ('always', 'session')
"""What `ToolContext.approve()` can offer besides "deny", widest first."""
CITATION_MARK = re.compile(r'[ \t]*\[[ \t]*(c\d+)[ \t]*\]|\[([^\[\]\n]{0,200})\]\([ \t]*(c\d+)[ \t]*\)')
"""A citation id in an answer, such as [c3]. Small models also write [ c3 ] or a link, [report.pdf](c3); the
page shows these as chips too (castorice_vue/src/utils/citations.js)."""
# Ollama's answer when a request does not fit the model's context window (checked with 0.40.22).
_CONTEXT_FULL = re.compile(r'request \((\d+) tokens\) exceeds the available context size \((\d+) tokens\)')


@dataclass(frozen=True)
class TurnLimits:
    max_steps: int = 8
    tool_timeout: float = 60.0
    max_consecutive_failures: int = 2
    approval_timeout: float = 600.0
    turn_cost_cap: Decimal | None = None
    """In CNY, like the prices. Token costs count only when the model's prices are known."""
    daily_cost_cap: Decimal | None = None
    spent_today: Decimal = Decimal(0)
    """What was spent earlier today (agent turns, chat messages, embeddings, Studio images and videos),
    counted against `daily_cost_cap`."""

    def __post_init__(self) -> None:
        if self.max_steps < 1 or self.max_consecutive_failures < 1:
            raise ValueError('max_steps and max_consecutive_failures must be at least 1')
        if any(cap is not None and cap <= 0 for cap in (self.turn_cost_cap, self.daily_cost_cap)):
            raise ValueError('cost caps must be positive; use None for no cap')


class TurnStopped(Exception):
    """Ends a turn early. The engine reports it as an `error` event."""

    def __init__(self, code: str, message: str, *, status: str = 'failed',
                 step_id: str | None = None, reason: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.step_id = step_id
        self.reason = reason


# Events that tools send through the Pydantic AI event stream while they run.
@dataclass(kw_only=True)
class CastoriceStepProgress(CustomEvent, ui=False):
    progress: float | None = None
    detail: str = ''


@dataclass(kw_only=True)
class CastoriceApprovalRequest(CustomEvent, ui=False):
    approval_id: str
    arguments_summary: str
    cost_estimate: CostEstimate | None = None
    choices: tuple[str, ...] = ()


@dataclass
class _Approval:
    """An `approval.required` waiting for `decide()`. The future gets the decision: 'once', 'session'
    or 'always', or None for no."""

    future: asyncio.Future[str | None]
    choices: tuple[str, ...] = ()
    always: Callable[[], bool | None] | None = None


@dataclass
class _ToolContext:
    """The `ToolContext` (agent/tools.py) handed to function tools."""

    call_id: str
    lang: str
    message_id: str
    attachments: Sequence[Attachment]
    _run: RunContext[Any]
    turn_state: dict[str, Any] = field(default_factory=dict)
    session_state: dict[str, Any] = field(default_factory=dict)
    _ask: Callable[[str, tuple[str, ...], Callable[[], bool | None] | None], Awaitable[str | None]] | None = None
    deadline: asyncio.Timeout | None = None
    """The tool's timeout, which `approve()` stops while the user decides."""
    charged: Decimal | None = None
    _cite: Callable[[Source], str] | None = None

    def cite(self, source: Source) -> str:
        return self._cite(source) if self._cite is not None else ''

    async def progress(self, progress: float | None = None, detail: str = '') -> None:
        await self._run.emit(CastoriceStepProgress(progress=progress, detail=detail))

    def charge(self, amount: Decimal) -> None:
        self.charged = (self.charged or Decimal(0)) + amount

    async def approve(self, summary: str, *, choices: Sequence[str] = (),
                      always: Callable[[], bool | None] | None = None) -> str:
        choices = tuple(choice for choice in CHOICES if choice in choices)
        if 'always' in choices and 'session' not in choices:
            raise ValueError('"always" needs "session" too, for when saving the permission fails')
        loop, deadline, left = asyncio.get_running_loop(), self.deadline, None
        if deadline is not None and not deadline.expired() and deadline.when() is not None:
            left = max(deadline.when() - loop.time(), 0.0)
            deadline.reschedule(None)
        try:
            decision = await self._ask(summary, choices, always) if self._ask is not None else None
        finally:
            if deadline is not None and left is not None and not deadline.expired():
                deadline.reschedule(loop.time() + left)
        if decision is None:
            raise ToolDeclined(summary)
        return decision


@dataclass
class _Step:
    tool: str
    spec: ToolSpec | None
    input: dict[str, Any]


@dataclass
class _Usage:
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    reasoning_tokens: int = 0
    tool_requests: dict[str, int] = field(default_factory=dict)
    cost: Decimal | None = None
    """Model requests, including DashScope tool fees; None without the model's prices."""
    tool_cost: Decimal = Decimal(0)
    """Paid function tools that ran (their cost estimates)."""

    @property
    def spent(self) -> Decimal:
        """What is known to have been spent."""
        return (self.cost or Decimal(0)) + self.tool_cost

    def add(self, usage: RequestUsage, price: ModelPrice | None) -> None:
        self.requests += 1
        self.input_tokens += usage.input_tokens
        self.output_tokens += usage.output_tokens
        self.cache_read_tokens += usage.cache_read_tokens
        self.reasoning_tokens += usage.output_reasoning_tokens or 0
        for key, count in usage.details.items():
            if key.endswith('_requests'):
                name = key.removesuffix('_requests')
                self.tool_requests[name] = self.tool_requests.get(name, 0) + count
        if price is not None:
            self.cost = (self.cost or Decimal(0)) + price.cost(usage)


@dataclass(eq=False, kw_only=True)
class _TurnControls(AbstractCapability[Any]):
    """Applies the turn's budget, steering and last-step rules around each model request."""

    turn: Turn

    @classmethod
    def get_serialization_name(cls) -> str | None:
        return None

    async def before_model_request(self, ctx: RunContext[Any], request_context: ModelRequestContext) -> ModelRequestContext:
        return self.turn._before_request(ctx, request_context)

    async def after_model_request(
        self, ctx: RunContext[Any], *, request_context: ModelRequestContext, response: ModelResponse
    ) -> ModelResponse:
        self.turn._after_response(ctx, response)
        return response


class Turn:
    """One user message and the agent's work on it. Iterate `events()` once."""

    def __init__(
        self,
        model: Model,
        prompt: str,
        *,
        images: Sequence[tuple[bytes, str]] = (),
        attachments: Sequence[Attachment] = (),
        history: Sequence[Mapping[str, Any]] = (),
        tools: Sequence[ToolSpec] = (),
        instructions: str | None = None,
        thinking: bool = True,
        lang: str = 'zh-CN',
        limits: TurnLimits | None = None,
        price: ModelPrice | None = None,
        approved_tools: set[str] | None = None,
        session_state: dict[str, Any] | None = None,
        message_id: str | None = None,
        conversation_id: str | None = None,
    ) -> None:
        self.message_id = message_id or f'msg_{uuid.uuid4().hex}'
        self.conversation_id = conversation_id
        self._model = model
        self._prompt = prompt
        self._images = list(images)
        self._attachments = tuple(attachments)
        self._history = history_messages(history)
        self._tools = {tool.name: tool for tool in tools}
        self._native = {tool.native: tool for tool in tools if tool.native}
        self._instructions = instructions
        self._thinking = thinking
        self._lang = language(lang)
        self._limits = limits or TurnLimits()
        self._price = price
        # Tools approved under the 'once' policy. The caller shares one set per conversation.
        self._approved_tools = approved_tools if approved_tools is not None else set()
        # What tools keep for the conversation (`ToolContext.session_state`); the caller shares one per conversation.
        self._session_state = session_state if session_state is not None else {}
        self._run: Any = None
        self._started = False
        self._finished = False
        self._cancel_requested = False
        self._last_request = False  # No model request can follow the current one.
        self._steering: list[str] = []
        self._approvals: dict[str, _Approval] = {}
        self._failures: dict[str, int] = {}
        self._steps: dict[str, _Step] = {}
        self._declined: set[str] = set()
        self._tool_state: dict[str, Any] = {}
        self._rendered: dict[str, Rendered] = {}
        self._citations: dict[tuple[Any, ...], str] = {}
        self._citation_sources: dict[str, Source] = {}
        self._step_citations: dict[str, list[str]] = {}
        """The citation ids of each running step, in the order its tool cited them."""
        self._sent_citations: set[str] = set()
        self._artifact_count = 0
        self._usage = _Usage()
        self._stop: TurnStopped | None = None

    # ------------------------------------------------------------ control from other requests
    @property
    def finished(self) -> bool:
        return self._finished

    def cancel(self) -> None:
        """Stop the turn: the model stream and any running tools are cancelled."""
        self._cancel_requested = True
        if self._run is not None:
            self._run.cancel()

    def steer(self, message: str) -> bool:
        """Queue a user message for the next model request. False if no request can follow any more."""
        message = message.strip()
        if self._finished or self._last_request or not message:
            return False
        self._steering.append(message)
        return True

    def decide(self, approval_id: str, approved: bool, scope: str | None = None) -> str | None:
        """Answer an `approval.required` event. Returns the decision: 'declined', 'once' for a plain
        approval, or the `scope` chosen from the event's `choices` ('session' when none is given), or
        None if there is no such pending approval. Raises ValueError for a scope the event does not offer.

        "always" calls the tool's `always` hook first, so the permission is saved before this returns;
        if saving fails, the decision becomes 'session'."""
        pending = self._approvals.get(approval_id)
        if pending is None or pending.future.done():
            return None
        if not approved:
            pending.future.set_result(None)
            return 'declined'
        if scope is not None and scope not in pending.choices:
            raise ValueError(f'This approval does not offer {scope!r}.')
        decision = (scope or 'session') if pending.choices else 'once'
        if decision == 'always' and pending.always is not None and not _saved(pending.always):
            decision = 'session'
        pending.future.set_result(decision)
        return decision

    # ------------------------------------------------------------ the loop
    async def events(self) -> AsyncIterator[ev._Event]:
        if self._started:
            raise RuntimeError('A turn runs only once.')
        self._started = True
        yield ev.MessageStart(message_id=self.message_id, conversation_id=self.conversation_id)
        status, error = 'completed', None
        try:
            async with self._agent().run_stream_events(
                self._user_prompt(),
                message_history=self._history or None,
                model_settings={'dashscope_enable_thinking': self._thinking},
                usage_limits=UsageLimits(request_limit=self._limits.max_steps),
            ) as run:
                self._run = run
                if self._cancel_requested:
                    run.cancel()
                async for event in run:
                    for out in self._translate(event):
                        yield out
                    if self._stop is not None:
                        raise self._stop
        except Exception as exc:  # Every failure ends the turn with an `error` event.
            status, error = self._classify(exc)
        finally:
            self._finished = True
            self._run = None
            for pending in self._approvals.values():
                pending.future.cancel()
        for out in self._close_open_steps():
            yield out
        if error is not None:
            yield error
        yield self._usage_event()
        yield ev.MessageEnd(message_id=self.message_id, status=status)

    def _agent(self) -> Agent[None, str]:
        tools = [self._function_tool(spec) for spec in self._tools.values() if spec.handler is not None]
        capabilities: list[Any] = [
            NativeTool(DashScopeBuiltinTool(name=spec.native))  # type: ignore[arg-type]
            for spec in self._tools.values() if spec.native
        ]
        capabilities.append(_TurnControls(turn=self))
        # `retries` counts Pydantic AI's own retries (invalid arguments): with the default of two
        # consecutive failures, a second invalid call in a row ends the turn too.
        return Agent(self._model, instructions=self._full_instructions(), tools=tools, capabilities=capabilities,
                     retries=self._limits.max_consecutive_failures - 1, name='castorice')

    def _full_instructions(self) -> str | None:
        notes = [self._instructions] if self._instructions else []
        for spec in self._tools.values():
            try:
                note = spec.instructions(self._lang) if spec.instructions else None
            except Exception:  # A tool's note is a help, not a reason to fail the turn.
                logger.exception('Instructions of tool %s failed', spec.name)
                continue
            if note and note not in notes:
                notes.append(note)
        if any(spec.cites for spec in self._tools.values()):
            notes.append(text(self._lang, 'citations.note'))
        if self._attachments:
            files = '\n'.join(f'- {item.filename} ({text(self._lang, f"kind.{item.kind}")}, file_id: {item.file_id})'
                              for item in self._attachments)
            notes.append(text(self._lang, 'attachments.list', files=files))
        return '\n\n'.join(notes) or None

    def _user_prompt(self) -> str | list[Any]:
        if not self._images:
            return self._prompt
        return [self._prompt, *(BinaryContent(data, media_type=media_type) for data, media_type in self._images)]

    # ------------------------------------------------------------ hooks around model requests
    def _before_request(self, ctx: RunContext[Any], request_context: ModelRequestContext) -> ModelRequestContext:
        self._check_budget()
        self._deliver_steering(ctx)
        if ctx.run_step >= self._limits.max_steps:
            self._last_request = True
            parameters = request_context.model_request_parameters
            final = InstructionPart(text(self._lang, 'turn.final_step'), dynamic=True)
            parameters = replace(parameters, function_tools=[], native_tools=[],
                                 instruction_parts=[*(parameters.instruction_parts or []), final])
            request_context = replace(request_context, model_request_parameters=parameters)
        return request_context

    def _after_response(self, ctx: RunContext[Any], response: ModelResponse) -> None:
        self._usage.add(response.usage, self._price)
        calls_tools = any(isinstance(part, ToolCallPart) and not isinstance(part, NativeToolCallPart)
                          for part in response.parts)
        if calls_tools:
            return
        if self._steering and not self._last_request:
            # The model has answered. Enqueued now, the message makes Pydantic AI send one more
            # request instead of ending the run.
            self._deliver_steering(ctx)
        else:
            self._last_request = True

    # ------------------------------------------------------------ cost caps
    def _currency(self) -> str:
        return self._price.currency if self._price else 'CNY'

    def _check_budget(self) -> None:
        limits, spent = self._limits, self._usage.spent
        if limits.turn_cost_cap is not None and spent >= limits.turn_cost_cap:
            message = text(self._lang, 'turn.budget', cap=money(limits.turn_cost_cap), currency=self._currency())
            raise TurnStopped('budget_exceeded', message, status='incomplete')
        if limits.daily_cost_cap is not None and limits.spent_today + spent >= limits.daily_cost_cap:
            message = text(self._lang, 'turn.daily_budget', cap=money(limits.daily_cost_cap), currency=self._currency())
            raise TurnStopped('budget_exceeded', message, status='incomplete')

    def _budget_left(self) -> Decimal | None:
        limits, spent = self._limits, self._usage.spent
        left = [cap - spent for cap in (limits.turn_cost_cap,) if cap is not None]
        if limits.daily_cost_cap is not None:
            left.append(limits.daily_cost_cap - limits.spent_today - spent)
        return min(left) if left else None

    def _over_budget(self, estimate: CostEstimate | None) -> str | None:
        """Why a paid tool call must not run, or None if the caps allow it."""
        left = self._budget_left()
        if estimate is None or left is None or estimate.amount <= left:
            return None
        return text(self._lang, 'tool.over_budget', amount=money(estimate.amount), left=money(max(left, Decimal(0))),
                    currency=estimate.currency)

    def _deliver_steering(self, ctx: RunContext[Any]) -> None:
        while self._steering:
            ctx.enqueue(self._steering.pop(0))

    # ------------------------------------------------------------ function tools
    def _function_tool(self, spec: ToolSpec) -> Tool[Any]:
        async def call(ctx: RunContext[Any], **arguments: Any) -> Any:
            return await self._call(spec, ctx, arguments)

        assert spec.parameters is not None
        return Tool.from_schema(call, name=spec.name, description=spec.description or None,
                                json_schema=spec.parameters.model_json_schema(), takes_ctx=True)

    async def _call(self, spec: ToolSpec, ctx: RunContext[Any], arguments: dict[str, Any]) -> Any:
        assert spec.parameters is not None and spec.handler is not None
        call_id = ctx.tool_call_id or ''
        try:
            parsed = spec.parameters.model_validate(arguments)
        except ValidationError as exc:
            raise ModelRetry(f'Invalid arguments for {spec.name}: {exc}') from exc
        estimate = spec.estimate_cost(parsed) if spec.estimate_cost else None
        reason = self._over_budget(estimate)
        if reason is None:
            if not await self._approve(spec, ctx, call_id, parsed, estimate):
                self._declined.add(call_id)
                raise ToolFailed(text(self._lang, 'tool.declined'))
            seconds = spec.timeout or self._limits.tool_timeout
            context = _ToolContext(call_id, self._lang, self.message_id, self._attachments, ctx,
                                   turn_state=self._tool_state, session_state=self._session_state,
                                   _ask=lambda summary, choices, always: self._ask(
                                       ctx, _clip(summary, MAX_APPROVAL_SUMMARY), choices=choices, always=always),
                                   _cite=lambda source: self._cite(call_id, source))
            try:
                try:
                    async with asyncio.timeout(seconds) as context.deadline:
                        output = await spec.handler(context, parsed)
                finally:
                    # Money a tool reports spending counts even if it then fails or is cancelled.
                    if context.charged is not None:
                        self._usage.tool_cost += context.charged
            except ModelRetry:
                raise
            except TimeoutError:
                reason = text(self._lang, 'reason.timeout', seconds=f'{seconds:g}')
            except ToolDeclined:
                self._declined.add(call_id)
                raise ToolFailed(text(self._lang, 'tool.declined')) from None
            except ToolFailed as exc:
                reason = exc.message
            except Exception as exc:  # A tool's error goes back to the model as its result.
                reason = str(exc) or type(exc).__name__
            else:
                self._failures.pop(spec.name, None)
                if estimate is not None and context.charged is None:
                    self._usage.tool_cost += estimate.amount
                self._rendered[call_id] = spec.rendered(output, parsed.model_dump(mode='json'), self._lang)
                return self._with_citation_reminder(call_id, output)
        reason = _shorten(reason)
        failures = self._failures.get(spec.name, 0) + 1
        self._failures[spec.name] = failures
        if failures >= self._limits.max_consecutive_failures:
            raise TurnStopped('tool_failed', self._failed_twice(spec.name, reason), step_id=call_id, reason=reason)
        raise ToolFailed(reason)

    def _with_citation_reminder(self, call_id: str, output: Any) -> Any:
        """What the model gets from a tool that cited sources: the result, ending with how to cite them. The
        instructions say it once; on 2026-12-17 minicpm5:15b-a2.5b cited a file it had read in 5 of 10 turns with
        that alone and in 10 of 10 with the reminder next to the id. The step's output, which the page shows and
        the database keeps, stays as the tool returned it."""
        ids = self._step_citations.get(call_id)
        if not ids:
            return output
        marks = [f'[{citation_id}]' for citation_id in ids]
        reminder = (text(self._lang, 'citations.reminder_one', id=marks[0]) if len(marks) == 1
                    else text(self._lang, 'citations.reminder_many', ids=' '.join(marks)))
        if isinstance(output, dict):
            return output if 'citation' in output else {**output, 'citation': reminder}
        if isinstance(output, (list, tuple)):
            return {'results': list(output), 'citation': reminder}
        if isinstance(output, str):
            return f'{output}\n\n{reminder}'
        return output

    async def _approve(self, spec: ToolSpec, ctx: RunContext[Any], call_id: str, arguments: BaseModel,
                       estimate: CostEstimate | None) -> bool:
        if spec.approval == 'auto' or (spec.approval == 'once' and spec.name in self._approved_tools):
            return True
        summary = _clip(json.dumps(arguments.model_dump(mode='json'), ensure_ascii=False), MAX_SUMMARY_ARGUMENTS)
        approved = await self._ask(ctx, summary, estimate) is not None
        if approved and spec.approval == 'once':
            self._approved_tools.add(spec.name)
        return approved

    async def _ask(self, ctx: RunContext[Any], summary: str, estimate: CostEstimate | None = None, *,
                   choices: tuple[str, ...] = (), always: Callable[[], bool | None] | None = None) -> str | None:
        """Emits `approval.required` for the running tool call and waits for `decide()`. Returns the
        decision, or None for no; no answer within `approval_timeout` counts as no."""
        approval_id = f'apr_{uuid.uuid4().hex[:16]}'
        pending = _Approval(asyncio.get_running_loop().create_future(), choices, always)
        self._approvals[approval_id] = pending
        try:
            await ctx.emit(CastoriceApprovalRequest(approval_id=approval_id, cost_estimate=estimate,
                                                    arguments_summary=summary, choices=choices))
            async with asyncio.timeout(self._limits.approval_timeout):
                return await pending.future
        except TimeoutError:
            return None
        finally:
            self._approvals.pop(approval_id, None)

    def _failed_twice(self, tool: str, reason: str) -> str:
        spec = self._tools.get(tool) or self._native.get(tool)
        return text(self._lang, 'tool.failed_twice', tool=spec.title(self._lang) if spec else tool, reason=reason)

    # ------------------------------------------------------------ Pydantic AI events -> protocol events
    def _translate(self, event: Any) -> Iterator[ev._Event]:
        if isinstance(event, PartStartEvent):
            part = event.part
            if isinstance(part, TextPart):
                if part.content:
                    yield ev.TextDelta(text=part.content)
            elif isinstance(part, ThinkingPart):
                if self._thinking and part.content:
                    yield ev.ReasoningDelta(text=part.content)
            elif isinstance(part, NativeToolCallPart):
                yield from self._native_call(part)
            elif isinstance(part, NativeToolReturnPart):
                yield from self._native_result(part)
        elif isinstance(event, PartDeltaEvent):
            delta = event.delta
            if isinstance(delta, TextPartDelta):
                if delta.content_delta:
                    yield ev.TextDelta(text=delta.content_delta)
            elif isinstance(delta, ThinkingPartDelta):
                if self._thinking and delta.content_delta:
                    yield ev.ReasoningDelta(text=delta.content_delta)
        elif isinstance(event, FunctionToolCallEvent):
            part = event.part
            yield from self._open_step(part.tool_call_id, self._tools.get(part.tool_name), part.tool_name, _arguments(part.args))
        elif isinstance(event, FunctionToolResultEvent):
            yield from self._function_result(event.part)
        elif isinstance(event, CastoriceStepProgress):
            if event.tool_call_id in self._steps:
                yield ev.StepProgress(step_id=event.tool_call_id, progress=event.progress, detail=event.detail)
        elif isinstance(event, CastoriceApprovalRequest):
            step = self._steps.get(event.tool_call_id or '')
            estimate = event.cost_estimate
            yield ev.ApprovalRequired(
                approval_id=event.approval_id, step_id=event.tool_call_id or '',
                tool=step.tool if step else event.tool_name or '', arguments_summary=event.arguments_summary,
                cost_estimate=ev.CostEstimate(amount=float(estimate.amount), currency=estimate.currency) if estimate else None,
                choices=list(event.choices) or None,
            )

    def _open_step(self, step_id: str, spec: ToolSpec | None, tool: str, arguments: dict[str, Any]) -> Iterator[ev._Event]:
        name = spec.name if spec else tool
        self._steps[step_id] = _Step(name, spec, arguments)
        yield ev.StepStart(step_id=step_id, tool=name, label=spec.label(self._lang) if spec else tool, input=arguments or None)

    def _native_call(self, part: NativeToolCallPart) -> Iterator[ev._Event]:
        arguments = _arguments(part.args)
        step = self._steps.get(part.tool_call_id)
        if step is None:
            yield from self._open_step(part.tool_call_id, self._native.get(part.tool_name), part.tool_name, arguments)
        elif arguments:
            # The finished item replaces the started one and may say more (the code that ran).
            step.input = arguments

    def _native_result(self, part: NativeToolReturnPart) -> Iterator[ev._Event]:
        if part.tool_call_id not in self._steps:
            yield from self._open_step(part.tool_call_id, self._native.get(part.tool_name), part.tool_name, {})
        step = self._steps.pop(part.tool_call_id)
        if part.outcome == 'failed':
            reason = _reason(part.content) or text(self._lang, 'reason.unknown')
            yield ev.StepEnd(step_id=part.tool_call_id, status='failed', summary=text(self._lang, 'step.failed', reason=reason),
                             input=step.input or None, output=_jsonable(part.content))
            failures = self._failures.get(step.tool, 0) + 1
            self._failures[step.tool] = failures
            if failures >= self._limits.max_consecutive_failures:
                self._stop = TurnStopped('tool_failed', self._failed_twice(step.tool, reason))
            return
        self._failures.pop(step.tool, None)
        rendered = (step.spec.rendered(part.content, step.input, self._lang) if step.spec
                    else Rendered(text(self._lang, 'step.done'), output=part.content))
        yield from self._finish(part.tool_call_id, step, rendered)

    def _function_result(self, part: ToolReturnPart) -> Iterator[ev._Event]:
        step = self._steps.pop(part.tool_call_id, None)
        if step is None:
            return
        if part.outcome != 'success' or part.tool_call_id in self._declined:
            self._step_citations.pop(part.tool_call_id, None)  # The model did not get what they named.
        if part.tool_call_id in self._declined:
            yield ev.StepEnd(step_id=part.tool_call_id, status='declined', summary=text(self._lang, 'step.declined'),
                             input=step.input or None)
        elif part.outcome in ('interrupted', 'skipped'):
            yield ev.StepEnd(step_id=part.tool_call_id, status='cancelled', summary=text(self._lang, 'step.cancelled'),
                             input=step.input or None)
        elif part.outcome != 'success':
            reason = _reason(part.content) or text(self._lang, 'reason.unknown')
            yield ev.StepEnd(step_id=part.tool_call_id, status='failed', summary=text(self._lang, 'step.failed', reason=reason),
                             input=step.input or None)
        else:
            rendered = self._rendered.pop(part.tool_call_id, None)
            if rendered is None:
                rendered = (step.spec.rendered(part.content, step.input, self._lang) if step.spec
                            else Rendered(text(self._lang, 'step.done'), output=part.content))
            yield from self._finish(part.tool_call_id, step, rendered)

    def _cite(self, step_id: str, source: Source) -> str:
        """The citation id of `source`, new if no step of the turn has used it, listed with the step."""
        key = (source.source_type, source.url, source.file_id, source.page, source.quote)
        citation_id = self._citations.get(key)
        if citation_id is None:
            citation_id = self._citations[key] = f'c{len(self._citations) + 1}'
            self._citation_sources[citation_id] = source
        cited = self._step_citations.setdefault(step_id, [])
        if citation_id not in cited:
            cited.append(citation_id)
        return citation_id

    def _finish(self, step_id: str, step: _Step, rendered: Rendered) -> Iterator[ev._Event]:
        # The sources the tool cited while it ran (ToolContext.cite), then those its result shows.
        for source in rendered.sources:
            self._cite(step_id, source)
        citation_ids = self._step_citations.pop(step_id, [])
        for citation_id in citation_ids:
            if citation_id not in self._sent_citations:
                self._sent_citations.add(citation_id)
                source = self._citation_sources[citation_id]
                yield ev.Citation(id=citation_id, source_type=source.source_type, title=source.title, url=source.url,
                                  file_id=source.file_id, page=source.page, quote=source.quote)
        artifact_ids: list[str] = []
        for media in rendered.media:
            self._artifact_count += 1
            artifact_id = f'a{self._artifact_count}'
            yield ev.Artifact(artifact_id=artifact_id, kind=media.kind, uri=media.uri, title=media.title)
            artifact_ids.append(artifact_id)
        yield ev.StepEnd(step_id=step_id, status='completed', summary=rendered.summary, citations=citation_ids,
                         artifacts=artifact_ids, input=step.input or None, output=_jsonable(rendered.output))

    # ------------------------------------------------------------ the end of a turn
    def _classify(self, exc: BaseException) -> tuple[str, ev.Error | None]:
        lang = self._lang
        stop = _find(exc, TurnStopped)
        if stop is not None:
            self._stop = stop
            return stop.status, ev.Error(code=stop.code, message=stop.message)  # type: ignore[arg-type]
        if self._cancel_requested or _find(exc, RunCancelled) is not None:
            return 'cancelled', None
        if isinstance(exc, UsageLimitExceeded):
            return 'incomplete', ev.Error(code='max_steps', message=text(lang, 'turn.max_steps', count=self._limits.max_steps))
        if isinstance(exc, ModelHTTPError):
            code = 'rate_limited' if exc.status_code == 429 else 'model_error'
            retryable = exc.status_code in (408, 409, 429) or exc.status_code >= 500
            message = _http_error_message(exc)
            if full := _CONTEXT_FULL.search(message):
                message = text(lang, 'turn.context_full', needed=full.group(1), size=full.group(2))
            return 'failed', ev.Error(code=code, message=message, retryable=retryable)
        if isinstance(exc, ModelAPIError):
            return 'failed', ev.Error(code='model_error', message=_message(exc), retryable=True)
        if isinstance(exc, UnexpectedModelBehavior):
            match = re.match(r"Tool '([^']+)' exceeded max retries", _message(exc))
            if match:
                # Pydantic AI's own retries (invalid arguments) ran out; close that tool's step as failed.
                tool = match.group(1)
                reason = _shorten(str(exc.__cause__)) if exc.__cause__ else text(lang, 'reason.unknown')
                step_id = next((key for key, step in reversed(self._steps.items()) if step.tool == tool), None)
                self._stop = TurnStopped('tool_failed', self._failed_twice(tool, reason), step_id=step_id, reason=reason)
                return 'failed', ev.Error(code='tool_failed', message=self._stop.message)
            return 'failed', ev.Error(code='model_error', message=_message(exc), retryable=True)
        logger.error('Agent turn %s failed', self.message_id, exc_info=exc)
        return 'failed', ev.Error(code='internal', message=text(lang, 'turn.internal', name=type(exc).__name__))

    def _close_open_steps(self) -> Iterator[ev._Event]:
        stop = self._stop
        for step_id, step in self._steps.items():
            if stop is not None and stop.step_id == step_id:
                summary = text(self._lang, 'step.failed', reason=stop.reason or text(self._lang, 'reason.unknown'))
                yield ev.StepEnd(step_id=step_id, status='failed', summary=summary, input=step.input or None)
            else:
                yield ev.StepEnd(step_id=step_id, status='cancelled', summary=text(self._lang, 'step.cancelled'),
                                 input=step.input or None)
        self._steps.clear()

    def _usage_event(self) -> ev.Usage:
        usage = self._usage
        tool_requests: dict[str, int] = {}
        for native, count in usage.tool_requests.items():
            spec = self._native.get(native)
            name = spec.name if spec else native
            tool_requests[name] = tool_requests.get(name, 0) + count
        known = usage.cost is not None and self._price is not None
        return ev.Usage(
            input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
            cost=float(round(usage.spent, 6)) if known else None,
            currency=self._price.currency if known else None,  # type: ignore[union-attr]
            requests=usage.requests, tool_requests=tool_requests,
            cache_read_tokens=usage.cache_read_tokens, reasoning_tokens=usage.reasoning_tokens,
        )


def build_model(route: Mapping[str, Any]) -> DashScopeResponsesModel:
    """The model for a settings route from Configuration.runtime(): {'provider', 'model', 'api_key', 'base_url'}.

    An Ollama route may also say whether the model can think ('can_think'), from Ollama's /api/show.
    """
    if route.get('provider') == 'ollama':
        return OllamaResponsesModel(route['model'], base_url=route.get('base_url') or DEFAULT_OLLAMA_URL,
                                    can_think=route.get('can_think', True))
    return DashScopeResponsesModel(route['model'], api_key=route.get('api_key') or '',
                                   base_url=route.get('base_url') or DEFAULT_BASE_URL)


def citation_ids(answer: str) -> list[str]:
    """The citation ids an answer uses, in order."""
    return [match[1] or match[3] for match in CITATION_MARK.finditer(answer)]


def strip_citations(answer: str) -> str:
    """An answer without its citation ids. Each turn numbers its citations from c1, so an earlier answer's
    ids would name the new turn's sources. A link keeps its text."""
    return CITATION_MARK.sub(lambda match: match[2] or '', answer)


def history_messages(messages: Sequence[Mapping[str, Any]]) -> list[ModelMessage]:
    """Earlier turns as Pydantic AI messages. Only the text of user and assistant messages is kept, and
    answers lose their citation ids: they named sources of their own turn."""
    result: list[ModelMessage] = []
    for message in messages:
        content = message.get('content')
        if not isinstance(content, str) or not content.strip():
            continue
        if message.get('role') == 'user':
            result.append(ModelRequest(parts=[UserPromptPart(content)]))
        elif message.get('role') == 'assistant':
            result.append(ModelResponse(parts=[TextPart(strip_citations(content))]))
    return result


_E = TypeVar('_E', bound=BaseException)


def _find(exc: BaseException | None, kind: type[_E]) -> _E | None:
    """`exc` or the first exception of `kind` among its causes, contexts and group members."""
    stack, seen = [exc], set()
    while stack:
        current = stack.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, kind):
            return current
        if isinstance(current, BaseExceptionGroup):
            stack.extend(current.exceptions)
        stack.extend((current.__cause__, current.__context__))
    return None


def _arguments(args: Any) -> dict[str, Any]:
    if isinstance(args, dict):
        return args
    if isinstance(args, str) and args.strip():
        try:
            value = json.loads(args)
        except ValueError:
            return {'raw': args}
        return value if isinstance(value, dict) else {'value': value}
    return {}


def _reason(content: Any) -> str:
    if isinstance(content, str):
        return _shorten(content)
    if isinstance(content, list) and content and all(isinstance(item, dict) and 'msg' in item for item in content):
        return _shorten('; '.join(str(item['msg']) for item in content))
    if content in (None, '', [], {}):
        return ''
    return _shorten(json.dumps(_jsonable(content), ensure_ascii=False))


def _shorten(value: str, limit: int = MAX_REASON_LENGTH) -> str:
    return _clip(' '.join(value.split()), limit)


def _saved(always: Callable[[], bool | None]) -> bool:
    """Runs a tool's "always" hook; False if it could not save the permission."""
    try:
        return always() is not False
    except Exception:
        logger.exception('Saving an "always allow" permission failed')
        return False


def _clip(value: str, limit: int) -> str:
    """Caps the length but keeps line breaks and spaces, as in an approval card's question and path."""
    value = value.strip()
    return value if len(value) <= limit else value[: limit - 1] + '…'


def _message(exc: BaseException) -> str:
    return _shorten(str(getattr(exc, 'message', None) or exc))


def _jsonable(value: Any) -> Any:
    return to_jsonable_python(value, fallback=str)


def _http_error_message(exc: ModelHTTPError) -> str:
    body = exc.body
    if isinstance(body, dict):
        error = body.get('error')
        message = (error.get('message') if isinstance(error, dict) else error) or body.get('message')
        if message:
            return _shorten(str(message))
    if isinstance(body, str) and body.strip():
        return _shorten(body)
    return f'HTTP {exc.status_code}'
