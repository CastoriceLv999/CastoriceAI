"""Web search for an Agent model running on this computer (ROADMAP 6.2), one DashScope request per search.

DashScope runs web search only inside its own model responses, so a local model cannot call it.
This function tool, offered to local models under the same name as the built-in `web_search`,
sends the query to the DashScope model chosen in the settings ('web_search' module) with the
built-in search tool switched on. The local model gets back a short digest of what the pages
say and the list of sources, not the pages themselves, so its small context window stays free.

Each search is billed to the DashScope account: the search model's tokens plus the per-request
search fee (agent/pricing.py). The tool reports that cost to the turn with `context.charge()`,
so it shows in the turn's cost and counts toward the cost caps.

Like tools.py, this module does not import Pydantic AI.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

import httpx
from pydantic import BaseModel, Field

from .pricing import TOOL_REQUEST_PRICES, price_for
from .text import text
from .tools import CostEstimate, Rendered, ToolContext, ToolError, ToolSpec, web_sources

logger = logging.getLogger(__name__)

SEARCH_TIMEOUT = 90.0
MAX_SOURCES = 8
MAX_DIGEST = 2400
MAX_OUTPUT_TOKENS = 1500
# For the estimate checked against the cost caps before a search; DashScope adds the pages it
# found to the search model's input.
ESTIMATED_INPUT_TOKENS = 12_000
ESTIMATED_OUTPUT_TOKENS = 800


class SearchWeb(BaseModel):
    query: str = Field(min_length=1, max_length=300,
                       description='What to look up, written as a search engine query.')


@dataclass(frozen=True)
class _Usage:
    """The fields of a request's usage that ModelPrice.cost() reads."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    details: Mapping[str, int] = field(default_factory=dict)


def hybrid_web_search(route: Callable[[], Mapping[str, Any]], *,
                      transport: httpx.AsyncBaseTransport | None = None) -> ToolSpec:
    """The tool. `route()` returns the search model's settings route ({'base_url', 'api_key', 'model'});
    `transport` replaces the network in tests."""

    async def search(context: ToolContext, args: SearchWeb) -> dict[str, Any]:
        settings = route()
        if not settings.get('api_key'):
            raise ToolError(text(context.lang, 'search.no_key'))
        prompt = text(context.lang, 'search.prompt', query=args.query, date=datetime.now().astimezone().date().isoformat())
        body = {'model': settings['model'], 'input': prompt, 'tools': [{'type': 'web_search'}],
                'enable_thinking': False, 'max_output_tokens': MAX_OUTPUT_TOKENS, 'stream': False}
        try:
            async with httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(SEARCH_TIMEOUT - 5, connect=10)) as client:
                response = await client.post(settings['base_url'].rstrip('/') + '/responses', json=body,
                                             headers={'Authorization': f"Bearer {settings['api_key']}"})
        except httpx.HTTPError as exc:
            raise ToolError(text(context.lang, 'search.unreachable', reason=str(exc) or type(exc).__name__)) from exc
        if response.status_code >= 400:
            raise ToolError(text(context.lang, 'search.http', status=response.status_code, reason=_error_text(response)))
        try:
            data = response.json()
        except ValueError as exc:
            raise ToolError(text(context.lang, 'search.bad_reply')) from exc
        if not isinstance(data, dict):
            raise ToolError(text(context.lang, 'search.bad_reply'))
        context.charge(_cost(settings['model'], data))
        if data.get('error') or data.get('status') == 'failed':
            raise ToolError(text(context.lang, 'search.failed', reason=_error_message(data.get('error'))))
        sources = _sources(data)
        if not sources:
            raise ToolError(text(context.lang, 'search.no_sources'))
        return {'query': args.query, 'digest': _digest(data),
                'sources': [{'title': source.title, 'url': source.url} for source in sources]}

    def estimate(args: SearchWeb) -> CostEstimate | None:
        price = price_for(route().get('model'))
        if price is None:
            return None
        usage = _Usage(ESTIMATED_INPUT_TOKENS, ESTIMATED_OUTPUT_TOKENS, details={'web_search_requests': 1})
        return CostEstimate(price.cost(usage), price.currency)

    return ToolSpec(
        'web_search', {'zh-CN': '正在联网搜索', 'en-US': 'Searching the web'}, {'zh-CN': '联网搜索', 'en-US': 'Web search'},
        risk='low',
        description=('Search the web for current or factual information you do not have, such as news, prices, '
                     'schedules or recent events. Returns a digest of what the pages say and their sources. Answer '
                     'from the digest and name the sources you used; search again with other words if it is not enough.'),
        parameters=SearchWeb, handler=search, render=_render, estimate_cost=estimate, timeout=SEARCH_TIMEOUT,
    )


def _sources(data: Mapping[str, Any]) -> list[Any]:
    """The pages the search read: each web_search_call item lists them in `action.sources`."""
    entries: list[Any] = []
    for item in data.get('output') or []:
        if isinstance(item, dict) and item.get('type') == 'web_search_call' and isinstance(item.get('action'), dict):
            entries.extend(item['action'].get('sources') or [])
    return list(web_sources(entries))[:MAX_SOURCES]


def _digest(data: Mapping[str, Any]) -> str:
    parts = [content.get('text') or '' for item in data.get('output') or []
             if isinstance(item, dict) and item.get('type') == 'message'
             for content in item.get('content') or [] if isinstance(content, dict) and content.get('type') == 'output_text']
    digest = '\n\n'.join(part.strip() for part in parts if part.strip())
    return digest if len(digest) <= MAX_DIGEST else digest[: MAX_DIGEST - 1] + '…'


def _cost(model: str, data: Mapping[str, Any]) -> Decimal:
    """What the search cost. Without the model's prices only the search fee is known."""
    usage = data.get('usage') if isinstance(data.get('usage'), dict) else {}
    requests = {f'{name}_requests': info['num_requests'] for name, info in (data.get('tool_usage') or {}).items()
                if isinstance(info, dict) and isinstance(info.get('num_requests'), int)}
    price = price_for(model)
    if price is None:
        logger.warning('No price for the web search model %s; counting only the search fee', model)
        return sum((TOOL_REQUEST_PRICES.get(key.removesuffix('_requests'), Decimal(0)) * count
                    for key, count in requests.items()), Decimal(0))
    cached = (usage.get('input_tokens_details') or {}).get('cached_tokens') or 0
    return price.cost(_Usage(int(usage.get('input_tokens') or 0), int(usage.get('output_tokens') or 0), int(cached), requests))


def _error_message(error: Any) -> str:
    if isinstance(error, dict):
        return str(error.get('message') or error.get('code') or error)
    return str(error or '')


def _error_text(response: httpx.Response) -> str:
    """DashScope errors look like {"error": {"message": ..., "code": ...}, "request_id": ...}."""
    try:
        body = response.json()
    except ValueError:
        return (response.text or response.reason_phrase)[:200]
    message = _error_message(body.get('error') or body.get('message') or body) if isinstance(body, dict) else str(body)
    return message[:200] or response.reason_phrase


def _render(output: Any, arguments: Mapping[str, Any], lang: str) -> Rendered:
    sources = web_sources(output.get('sources') if isinstance(output, dict) else None)
    summary = text(lang, 'web_search.found', count=len(sources)) if sources else text(lang, 'web_search.none')
    return Rendered(summary, sources=sources, output=output)


__all__ = ('SearchWeb', 'hybrid_web_search')
