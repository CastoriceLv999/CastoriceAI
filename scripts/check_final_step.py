"""Live check: does DashScope accept the engine's last step, which is sent without tools?

On the last step (TurnLimits.max_steps) the engine sends no tools and tells the model to answer
(agent/engine.py, `Turn._before_request`). The input of that request still holds the tool items of
the earlier steps. This runs real turns with max_steps=2 to see whether DashScope accepts them:

  function  Step 1 calls a function tool. Step 2 has no tools; its input holds the
            function_call and function_call_output items.
  mixed     Step 1 runs web_search and then calls a function tool. Step 2 has no tools; its input
            also holds the web_search_call items.

This calls the real DashScope API, so it uses quota (a few fen with qwen4-35b-a3b). It reads the
key from DASHSCOPE_API_KEY and never prints it. It prints only the shape of each request (keys,
tool types, input item types), the events, the answer and the usage, and saves nothing.

Usage (from Beta1.0):
  .venv\\Scripts\\python.exe scripts\\check_final_step.py
  .venv\\Scripts\\python.exe scripts\\check_final_step.py --cases function
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'castorice_backend'))

from agent.engine import Turn, TurnLimits  # noqa: E402
from agent.pricing import price_for  # noqa: E402
from agent.text import text  # noqa: E402
from agent.tools import ToolSpec, default_registry  # noqa: E402
from providers.dashscope_responses import DEFAULT_BASE_URL, DashScopeResponsesModel  # noqa: E402

CASES = ('function', 'mixed')
LANG = 'zh-CN'
CASE_TIMEOUT = 240


class LookupCode(BaseModel):
    word: str = Field(description='要查询的单词')


class SaveNote(BaseModel):
    note: str = Field(description='要保存的一句话')


async def lookup_code(ctx: Any, args: LookupCode) -> dict[str, str]:
    return {'word': args.word, 'code': f'CX-{sum(map(ord, args.word.lower())) % 10000:04d}'}


async def save_note(ctx: Any, args: SaveNote) -> dict[str, Any]:
    return {'saved': True, 'characters': len(args.note)}


LOOKUP = ToolSpec('lookup_code', {'zh-CN': '正在查询编号', 'en-US': 'Looking up the code'},
                  description='查询单词的内部编号。用户要编号时必须调用。', parameters=LookupCode, handler=lookup_code)
SAVE = ToolSpec('save_note', {'zh-CN': '正在保存笔记', 'en-US': 'Saving the note'},
                description='保存一句话笔记。', parameters=SaveNote, handler=save_note)


class ShapeTransport(httpx.AsyncBaseTransport):
    """Keeps the shape of each request in memory: no headers, no text, nothing written to disk."""

    def __init__(self) -> None:
        self.inner = httpx.AsyncHTTPTransport()
        self.shapes: list[dict[str, Any]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b'{}')
        shape = {
            'keys': sorted(key for key in body if key not in ('model', 'input', 'stream')),
            'tools': [tool.get('type') for tool in body.get('tools') or []],
            'input': [item.get('type') or item.get('role') for item in body.get('input') or []],
            'final': text(LANG, 'turn.final_step') in (body.get('instructions') or ''),
            'status': None,
        }
        self.shapes.append(shape)
        response = await self.inner.handle_async_request(request)
        shape['status'] = response.status_code
        return response

    async def aclose(self) -> None:
        await self.inner.aclose()


def compact(kinds: list[str]) -> str:
    """Event kinds in order, with runs of the same kind counted: text.delta×12."""
    runs: list[list[Any]] = []
    for kind in kinds:
        if runs and runs[-1][0] == kind:
            runs[-1][1] += 1
        else:
            runs.append([kind, 1])
    return ' → '.join(kind if count == 1 else f'{kind}×{count}' for kind, count in runs)


async def run_case(case: str, model: DashScopeResponsesModel, transport: ShapeTransport) -> dict[str, Any]:
    if case == 'function':
        prompt = '请调用 lookup_code 工具查询单词 castor 的编号，然后告诉我编号是多少。'
        tools = [LOOKUP]
    else:
        prompt = ('先联网搜索 Python 当前最新的稳定版本号，然后调用 save_note 工具把一句话总结保存下来，'
                  '最后告诉我保存了什么。')
        tools = [*default_registry().select(['web_search']), SAVE]
    turn = Turn(model, prompt, tools=tools, instructions='用提问的语言简短回答。', lang=LANG,
                limits=TurnLimits(max_steps=2, tool_timeout=30, turn_cost_cap=Decimal('0.5')),
                price=price_for(model.model_name))
    first = len(transport.shapes)
    kinds: list[str] = []
    answer, status, error, usage, steps = [], None, None, None, []
    async with asyncio.timeout(CASE_TIMEOUT):
        async for event in turn.events():
            kinds.append(event.type)
            if event.type == 'text.delta':
                answer.append(event.text)
            elif event.type == 'step.end':
                steps.append(f'{event.step_id[:12]}… {event.status}: {event.summary}')
            elif event.type == 'error':
                error = f'{event.code}: {event.message[:300]}'
            elif event.type == 'usage':
                usage = event
            elif event.type == 'message.end':
                status = event.status
    shapes = transport.shapes[first:]
    final = [shape for shape in shapes if shape['final']]
    answer_text = ''.join(answer).strip()
    if not final:
        verdict = 'NOT REACHED: the model answered before the last step'
    elif final[-1]['status'] != 200:
        verdict = f'FAIL: the last step got HTTP {final[-1]["status"]}'
    elif final[-1]['tools'] or 'tools' in final[-1]['keys']:
        verdict = 'FAIL: the last step still sent tools'
    elif status != 'completed' or not answer_text:
        verdict = f'FAIL: the turn ended {status}'
    else:
        verdict = 'PASS'
    return {'case': case, 'verdict': verdict, 'status': status, 'error': error, 'events': compact(kinds),
            'steps': steps, 'requests': shapes, 'answer': answer_text[:300], 'usage': usage}


def report(outcome: dict[str, Any]) -> None:
    print(f'verdict: {outcome["verdict"]}')
    print(f'status: {outcome["status"]}' + (f'  error: {outcome["error"]}' if outcome['error'] else ''))
    print(f'events: {outcome["events"]}')
    for step in outcome['steps']:
        print(f'step: {step}')
    for number, shape in enumerate(outcome['requests'], 1):
        print(f'request {number}: HTTP {shape["status"]}  last_step={shape["final"]}  keys={shape["keys"]}')
        print(f'  tools={shape["tools"]}')
        print(f'  input={shape["input"]}')
    print(f'answer: {outcome["answer"]}')
    usage = outcome['usage']
    if usage is not None:
        cost = 'unknown' if usage.cost is None else f'{usage.cost:.4f} {usage.currency}'
        print(f'usage: requests={usage.requests} input={usage.input_tokens} output={usage.output_tokens} '
              f'reasoning={usage.reasoning_tokens} tool_requests={usage.tool_requests} cost={cost}')


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--cases', default=','.join(CASES))
    # The user chose qwen4-35b-a3b for spikes and live checks on 2026-12-16, to keep the cost down.
    parser.add_argument('--model', default='qwen4-35b-a3b')
    parser.add_argument('--base-url', default=os.getenv('RESPONSES_BASE_URL', DEFAULT_BASE_URL))
    args = parser.parse_args()
    key = os.getenv('DASHSCOPE_API_KEY', '')
    if not key or key == 'offline-test-key':
        print('Set DASHSCOPE_API_KEY to a real DashScope key first.')
        return 2
    cases = [c.strip() for c in args.cases.split(',') if c.strip()]
    unknown = sorted(set(cases) - set(CASES))
    if unknown:
        print(f'Unknown cases: {", ".join(unknown)}. Choose from: {", ".join(CASES)}')
        return 2
    transport = ShapeTransport()
    verdicts = []
    async with httpx.AsyncClient(transport=transport, timeout=180) as client:
        model = DashScopeResponsesModel(args.model, api_key=key, base_url=args.base_url, http_client=client)
        for case in cases:
            print(f'--- {case} ({args.model})', flush=True)
            try:
                outcome = await run_case(case, model, transport)
            except TimeoutError:
                print(f'verdict: FAIL: no end after {CASE_TIMEOUT} s')
                verdicts.append('FAIL')
                continue
            report(outcome)
            verdicts.append(outcome['verdict'])
    if any(verdict.startswith('FAIL') for verdict in verdicts):
        return 1
    return 0 if all(verdict == 'PASS' for verdict in verdicts) else 3


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
