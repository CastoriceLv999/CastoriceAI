"""Phase 1 spike: how the DashScope Responses API handles Castorice's mix of tools.

This calls the real DashScope API, so it uses quota. It reads the key from DASHSCOPE_API_KEY
and never prints it. Questions answered:

  mixed     Are built-in tools and function tools accepted in the same request? After the
            function call, are the earlier built-in items accepted when sent back as input?
  previous  Does DashScope keep conversation state through `previous_response_id`?
  web_search, web_extractor, code_interpreter, web_search_image
            What the stream events of each built-in tool look like.

Each case is capped at 4 model requests. The raw stream of every request is saved outside the
repository (default %TEMP%\\castorice-spike) to build offline test fixtures from.

Usage (from Beta1.0):
  .venv\\Scripts\\python.exe scripts\\spike_dashscope_responses.py
  .venv\\Scripts\\python.exe scripts\\spike_dashscope_responses.py --cases mixed,previous
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'castorice_backend'))

from pydantic_ai import Agent  # noqa: E402
from pydantic_ai.capabilities import NativeTool  # noqa: E402
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError  # noqa: E402
from pydantic_ai.messages import ModelResponse, NativeToolCallPart, ToolCallPart  # noqa: E402
from pydantic_ai.usage import UsageLimits  # noqa: E402

from providers.dashscope_responses import DEFAULT_BASE_URL, DashScopeBuiltinTool, DashScopeResponsesModel  # noqa: E402

CASES = ('mixed', 'previous', 'web_search', 'web_extractor', 'code_interpreter', 'web_search_image')


class RecordingTransport(httpx.AsyncBaseTransport):
    """Saves each request body and raw response body of the current case."""

    def __init__(self, folder: Path) -> None:
        self.inner = httpx.AsyncHTTPTransport()
        self.folder = folder
        self.case = 'case'
        self.count = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.count += 1
        stem = self.folder / f'{self.case}-{self.count}'
        stem.with_suffix('.request.json').write_bytes(request.content)
        response = await self.inner.handle_async_request(request)
        body = b''.join([chunk async for chunk in response.stream])
        await response.aclose()
        stem.with_suffix('.response.txt').write_bytes(body)
        return httpx.Response(response.status_code, headers=response.headers, content=body, request=request)

    async def aclose(self) -> None:
        await self.inner.aclose()


def save_note(title: str, text: str) -> str:
    """Save a short note for the user.

    Args:
        title: A short title.
        text: The note, one sentence.
    """
    return f'Saved note "{title}".'


def item_types(folder: Path, case: str) -> list[list[str]]:
    """The output item types of each recorded response of a case, in order."""
    result = []
    for path in sorted(folder.glob(f'{case}-*.response.txt'), key=lambda p: int(p.stem.split('-')[-1].split('.')[0])):
        types = []
        for line in path.read_text('utf-8', errors='replace').splitlines():
            if line.startswith('data:') and '"response.output_item.done"' in line:
                try:
                    types.append(json.loads(line[5:].strip())['item']['type'])
                except (ValueError, KeyError):
                    pass
        result.append(types)
    return result


async def run_agent_case(name, model, prompt, builtins, *, tools=(), settings=None) -> dict[str, Any]:
    agent = Agent(
        model,
        instructions='Answer in the language of the question. Be brief.',
        tools=list(tools),
        capabilities=[NativeTool(DashScopeBuiltinTool(name=tool)) for tool in builtins],
    )
    outcome: dict[str, Any] = {'case': name, 'builtins': list(builtins), 'function_tools': [t.__name__ for t in tools]}
    try:
        async with agent.run_stream_events(prompt, model_settings=settings, usage_limits=UsageLimits(request_limit=4)) as run:
            async for _ in run:
                pass
        result = run.result
    except ModelHTTPError as exc:
        outcome.update(ok=False, error=f'HTTP {exc.status_code}: {json.dumps(exc.body, ensure_ascii=False)[:500]}')
        return outcome
    except ModelAPIError as exc:
        outcome.update(ok=False, error=str(exc)[:500])
        return outcome
    responses = [m for m in result.all_messages() if isinstance(m, ModelResponse)]
    outcome.update(
        ok=True,
        requests=len(responses),
        function_calls=[p.tool_name for m in responses for p in m.parts if isinstance(p, ToolCallPart)],
        builtin_calls=[p.tool_name for m in responses for p in m.parts if isinstance(p, NativeToolCallPart)],
        answer=str(result.output)[:300],
        input_tokens=result.usage.input_tokens,
        output_tokens=result.usage.output_tokens,
        tool_details={k: v for k, v in result.usage.details.items() if k.endswith('_requests')},
    )
    return outcome


async def run_previous_case(client: httpx.AsyncClient, base_url: str, key: str, model: str) -> dict[str, Any]:
    headers = {'Authorization': f'Bearer {key}'}
    url = f'{base_url}/responses'
    first = await client.post(url, headers=headers, json={
        'model': model, 'input': 'Remember the code word "blue butterfly". Reply only "OK".'})
    outcome: dict[str, Any] = {'case': 'previous', 'first_status': first.status_code}
    if first.status_code >= 400:
        outcome.update(ok=False, error=first.text[:500])
        return outcome
    second = await client.post(url, headers=headers, json={
        'model': model, 'previous_response_id': first.json().get('id'),
        'input': 'What was the code word? Reply with the code word only.'})
    outcome['second_status'] = second.status_code
    if second.status_code >= 400:
        outcome.update(ok=False, error=second.text[:500])
        return outcome
    text = ''.join(c.get('text', '') for item in second.json().get('output') or [] if item.get('type') == 'message'
                   for c in item.get('content') or [])
    outcome.update(ok=True, answer=text[:200], remembers='butterfly' in text.lower())
    return outcome


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--cases', default=','.join(CASES))
    # The user chose qwen4-35b-a3b for spikes on 2026-12-16, to keep the cost down.
    parser.add_argument('--model', default='qwen4-35b-a3b')
    parser.add_argument('--base-url', default=os.getenv('RESPONSES_BASE_URL', DEFAULT_BASE_URL))
    parser.add_argument('--out', default=str(Path(tempfile.gettempdir()) / 'castorice-spike'))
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
    folder = Path(args.out)
    folder.mkdir(parents=True, exist_ok=True)
    transport = RecordingTransport(folder)
    summary = []
    async with httpx.AsyncClient(transport=transport, timeout=180) as client:
        def model() -> DashScopeResponsesModel:
            return DashScopeResponsesModel(args.model, api_key=key, base_url=args.base_url, http_client=client)

        for case in cases:
            transport.case, transport.count = case, 0
            print(f'--- {case}', flush=True)
            if case == 'mixed':
                prompt = ('Search the web for today\'s weather in Beijing, then call save_note to save a one-sentence '
                          'summary, then tell me what you saved.')
                outcome = await run_agent_case(case, model(), prompt, ['web_search'], tools=[save_note])
                if not outcome['ok'] and 'HTTP 400' in outcome.get('error', ''):
                    transport.case, transport.count = 'mixed-noreplay', 0
                    retry = await run_agent_case('mixed-noreplay', model(), prompt, ['web_search'], tools=[save_note],
                                                 settings={'dashscope_replay_builtin_items': False})
                    summary.append(outcome)
                    outcome = retry
            elif case == 'previous':
                outcome = await run_previous_case(client, args.base_url, key, args.model)
            elif case == 'web_search':
                outcome = await run_agent_case(case, model(), 'What is the latest stable Python version? Search the web.', ['web_search'])
            elif case == 'web_extractor':
                outcome = await run_agent_case(case, model(), 'Read https://www.python.org/downloads/ and tell me the newest version listed.',
                                               ['web_search', 'web_extractor'])
            elif case == 'code_interpreter':
                outcome = await run_agent_case(case, model(), 'Use code to compute 2**100 and give the result.', ['code_interpreter'])
            else:
                outcome = await run_agent_case(case, model(), 'Find a few pictures of blue butterflies.', ['web_search_image'])
            if case != 'previous':
                outcome['item_types_per_request'] = item_types(folder, transport.case)
            summary.append(outcome)
            print(json.dumps(outcome, ensure_ascii=False, indent=2), flush=True)
    (folder / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), 'utf-8')
    print(f'Raw requests and responses: {folder}')
    return 0 if all(item.get('ok') for item in summary) else 1


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
