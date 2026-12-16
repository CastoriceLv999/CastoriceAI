"""Offline tests for an Agent model on the local Ollama server, and its web search through DashScope.

The local model is the Ollama adapter talking to the fake server from test_dashscope_responses.py;
the web search's DashScope request goes to an httpx.MockTransport. No network, GPU or API quota is
used. Request and reply shapes follow what Ollama 0.40.22 and DashScope sent on 2026-12-16.
"""
import asyncio
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from agent.api import LOCAL_PRICE, agent_router, ollama_capabilities
from agent.charts import CHART_TOOL
from agent.engine import ModelPrice, Turn, TurnLimits, build_model
from agent.tools import BUILTIN_TOOLS, CostEstimate, ToolError, ToolRegistry, web_sources
from agent.web_search import SearchWeb, hybrid_web_search
from configuration import Configuration
from providers.dashscope_responses import DEFAULT_BASE_URL, DashScopeResponsesModel
from providers.ollama_responses import OllamaResponsesModel
from test_agent_engine import answer, call, collect, kinds, of, order_tool, outputs, parse_sse
from test_dashscope_responses import FakeDashScope

SEARCH_ROUTE = {'provider': 'dashscope', 'base_url': DEFAULT_BASE_URL, 'api_key': 'offline-test-key', 'model': 'qwen4-35b-a3b'}
LOCAL_ROUTE = {'provider': 'ollama', 'base_url': 'http://127.0.0.1:11434', 'api_key': '', 'model': 'qwen3.5:4b'}
ALL_CAPABILITIES = ['completion', 'vision', 'tools', 'thinking']
# qwen4-35b-a3b: 9,000 input tokens at 0.4 CNY and 300 output tokens at 2.4 CNY per million, plus one
# search at 0.004 CNY.
SEARCH_COST = Decimal('0.00832')


def local_model(fake, name='qwen3.5:4b', **kwargs):
    return OllamaResponsesModel(name, http_client=httpx.AsyncClient(transport=httpx.MockTransport(fake)), **kwargs)


def search_reply(sources=(('https://example.com/a', 'Paris weather today'), ('https://example.org/b', None)),
                 digest='Paris: 20 °C and sunny today (example.com).', searches=1):
    output = [{'id': 'msg_0', 'type': 'message', 'role': 'assistant', 'status': 'completed',
               'content': [{'type': 'output_text', 'text': digest, 'annotations': []}]}]
    if searches:
        action = {'type': 'search', 'query': 'Paris weather',
                  'sources': [{'type': 'url', 'url': url, **({'title': title} if title else {})} for url, title in sources]}
        output.insert(0, {'id': 'ws_1', 'type': 'web_search_call', 'status': 'completed', 'action': action})
    return {'id': 'resp_search', 'status': 'completed', 'output': output,
            'usage': {'input_tokens': 9000, 'output_tokens': 300, 'total_tokens': 9300, 'input_tokens_details': {'cached_tokens': 0}},
            'tool_usage': {'web_search': {'num_requests': searches}} if searches else {}}


class FakeSearch:
    """DashScope's answer to each web search: queued (status, JSON body) pairs, or an exception to raise."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, request):
        self.requests.append({'url': str(request.url), 'headers': request.headers, 'body': json.loads(request.content)})
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        status, payload = response
        return httpx.Response(status, json=payload)

    def tool(self, route=SEARCH_ROUTE):
        return hybrid_web_search(lambda: route, transport=httpx.MockTransport(self))


class Context:
    """The ToolContext a handler gets, for calling the web search handler directly."""

    def __init__(self, lang='zh-CN'):
        self.lang, self.call_id, self.message_id, self.attachments = lang, 'call_1', 'msg_1', ()
        self.charged = Decimal(0)

    async def progress(self, progress=None, detail=''):
        pass

    def charge(self, amount):
        self.charged += amount


class OllamaModelTests(unittest.IsolatedAsyncioTestCase):
    async def test_requests_go_to_the_local_server_in_ollamas_dialect(self):
        fake = FakeDashScope(answer('你好。'), answer('Hello.'), answer('Hi.'))
        await collect(Turn(local_model(fake), '你好', thinking=False))
        await collect(Turn(local_model(fake), 'Hello', thinking=True))
        await collect(Turn(local_model(fake, can_think=False), 'Hi', thinking=False))
        off, on, cannot = (request['body'] for request in fake.requests)
        self.assertEqual(fake.requests[0]['url'], 'http://127.0.0.1:11434/v1/responses')
        # Ollama ignores DashScope's enable_thinking; it switches thinking off with a reasoning effort.
        self.assertEqual(off['reasoning'], {'effort': 'none'})
        for body in (off, on, cannot):
            self.assertNotIn('enable_thinking', body)
        self.assertNotIn('reasoning', on)
        self.assertNotIn('reasoning', cannot)

    def test_build_model_picks_the_adapter_by_provider(self):
        local = build_model(LOCAL_ROUTE)
        self.assertIsInstance(local, OllamaResponsesModel)
        self.assertEqual((local.base_url, local.system), ('http://127.0.0.1:11434/v1', 'ollama'))
        self.assertEqual(local.supported_native_tools(), frozenset())
        cloud = build_model(SEARCH_ROUTE)
        self.assertIs(type(cloud), DashScopeResponsesModel)
        self.assertEqual(cloud.base_url, DEFAULT_BASE_URL)

    async def test_a_full_context_window_names_the_ollama_setting(self):
        message = 'request (11136 tokens) exceeds the available context size (4096 tokens), try increasing it'
        fake = FakeDashScope((400, {'error': {'message': message, 'type': 'invalid_request_error'}}))
        events = await collect(Turn(local_model(fake), 'A long question', lang='en-US'))
        error = of(events, 'error')[0]
        self.assertEqual((error.code, events[-1].status), ('model_error', 'failed'))
        self.assertIn('4096', error.message)
        self.assertIn('11136', error.message)
        self.assertIn("Ollama's settings", error.message)


class WebSearchToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_returns_a_digest_and_sources_and_charges_its_cost(self):
        search = FakeSearch((200, search_reply()))
        tool, context = search.tool(), Context()
        output = await tool.handler(context, SearchWeb(query='巴黎今天天气'))

        self.assertEqual(output['digest'], 'Paris: 20 °C and sunny today (example.com).')
        self.assertEqual(output['sources'], [{'title': 'Paris weather today', 'url': 'https://example.com/a'},
                                             {'title': 'example.org', 'url': 'https://example.org/b'}])
        self.assertEqual(context.charged, SEARCH_COST)
        request = search.requests[0]
        self.assertEqual(request['url'], DEFAULT_BASE_URL + '/responses')
        self.assertEqual(request['headers']['authorization'], 'Bearer offline-test-key')
        body = request['body']
        self.assertEqual((body['model'], body['tools'], body['enable_thinking'], body['stream']),
                         ('qwen4-35b-a3b', [{'type': 'web_search'}], False, False))
        self.assertIn('巴黎今天天气', body['input'])
        rendered = tool.rendered(output, {'query': '巴黎今天天气'}, 'zh-CN')
        self.assertEqual(rendered.summary, '找到 2 个来源')
        self.assertEqual([source.url for source in rendered.sources], ['https://example.com/a', 'https://example.org/b'])

    def test_a_page_listed_twice_is_one_source(self):
        page = 'https://news.example.cn/2026-12-11/detail-abc4930289.d.html'
        entries = [{'type': 'url', 'url': page + '?oid=junk-text-one&vt=4'}, {'type': 'url', 'url': page + '?vt=4'},
                   # These sites tell articles apart by the query string, so only identical links merge.
                   {'type': 'url', 'url': 'https://baijiahao.baidu.com/s?id=1850000000000000001'},
                   {'type': 'url', 'url': 'https://baijiahao.baidu.com/s?id=1850000000000000002'},
                   {'type': 'url', 'url': 'https://baijiahao.baidu.com/s?id=1850000000000000002'},
                   {'type': 'url', 'url': 'https://www.example.com/watch?v=abc'},
                   {'type': 'url', 'url': 'https://www.example.com/watch?v=xyz', 'title': 'Video xyz'},
                   {'type': 'url', 'url': None}, 42]
        self.assertEqual([(source.url, source.title) for source in web_sources(entries)], [
            (page + '?vt=4', 'news.example.cn'),
            ('https://baijiahao.baidu.com/s?id=1850000000000000001', 'baijiahao.baidu.com'),
            ('https://baijiahao.baidu.com/s?id=1850000000000000002', 'baijiahao.baidu.com'),
            ('https://www.example.com/watch?v=abc', 'www.example.com'),
            ('https://www.example.com/watch?v=xyz', 'Video xyz')])

    async def test_failures_are_tool_errors_and_spent_money_still_counts(self):
        unauthorized = (401, {'error': {'message': 'Invalid API-key provided.', 'code': 'invalid_api_key'}})
        search = FakeSearch(unauthorized, (200, search_reply(searches=0)), httpx.ConnectError('connection refused'))
        tool = search.tool()

        context = Context()
        with self.assertRaises(ToolError) as caught:
            await tool.handler(context, SearchWeb(query='q'))
        self.assertIn('401', str(caught.exception))
        self.assertIn('Invalid API-key provided.', str(caught.exception))
        self.assertEqual(context.charged, 0)

        context = Context()  # The model answered without searching: its tokens were still billed.
        with self.assertRaises(ToolError) as caught:
            await tool.handler(context, SearchWeb(query='q'))
        self.assertEqual(str(caught.exception), '搜索没有找到网页来源')
        self.assertEqual(context.charged, Decimal('0.00432'))

        with self.assertRaises(ToolError) as caught:
            await tool.handler(Context('en-US'), SearchWeb(query='q'))
        self.assertIn('Could not reach DashScope web search', str(caught.exception))

        no_key = FakeSearch()
        with self.assertRaises(ToolError) as caught:
            await no_key.tool({**SEARCH_ROUTE, 'api_key': ''}).handler(Context(), SearchWeb(query='q'))
        self.assertIn('API Key', str(caught.exception))
        self.assertEqual(no_key.requests, [])

    def test_estimate_uses_the_search_models_prices(self):
        self.assertEqual(FakeSearch().tool().estimate_cost(SearchWeb(query='q')), CostEstimate(Decimal('0.01072')))
        self.assertIsNone(FakeSearch().tool({**SEARCH_ROUTE, 'model': 'unknown-model'}).estimate_cost(SearchWeb(query='q')))


class LocalTurnTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_local_turn_searches_through_dashscope_and_costs_only_the_search(self):
        search = FakeSearch((200, search_reply()))
        fake = FakeDashScope(call('call_1', {'query': '巴黎今天天气'}, name='web_search'), answer('巴黎今天 20 °C，晴。'))
        tools = ToolRegistry([search.tool(), CHART_TOOL]).select(None)
        events = await collect(Turn(local_model(fake), '巴黎今天天气怎么样', tools=tools, price=LOCAL_PRICE))

        self.assertEqual(kinds(events), ['message.start', 'step.start', 'citation', 'citation', 'step.end',
                                         'text.delta', 'usage', 'message.end'])
        step = of(events, 'step.end')[0]
        self.assertEqual((step.status, step.summary, step.citations), ('completed', '找到 2 个来源', ['c1', 'c2']))
        usage = of(events, 'usage')[0]
        self.assertEqual((usage.cost, usage.currency), (float(SEARCH_COST), 'CNY'))
        first = fake.requests[0]['body']
        self.assertEqual([(tool['type'], tool['name']) for tool in first['tools']], [('function', 'web_search'), ('function', 'create_chart')])
        returned = json.loads(outputs(fake.requests[1])[0]['output'])
        self.assertEqual(returned['digest'], 'Paris: 20 °C and sunny today (example.com).')

    async def test_charged_cost_replaces_the_estimate_and_counts_on_failure(self):
        async def fails(context, args):
            context.charge(Decimal('0.5'))
            raise ToolError('the service broke after billing')

        async def works(context, args):
            context.charge(Decimal('0.25'))
            return {'ok': True}

        free = ModelPrice(Decimal(0), Decimal(0))
        for handler, cost in ((fails, 0.5), (works, 0.25)):
            with self.subTest(handler.__name__):
                fake = FakeDashScope(call('call_1', {'order_id': 'A1'}), answer('Done.'))
                tool = order_tool(handler, estimate_cost=lambda args: CostEstimate(Decimal('2')))
                events = await collect(Turn(fake.model(), 'Check A1', tools=[tool], price=free))
                self.assertEqual(of(events, 'usage')[0].cost, cost)

    async def test_a_charge_over_the_cap_stops_the_next_request(self):
        async def costly(context, args):
            context.charge(Decimal('0.5'))
            return {'ok': True}

        fake = FakeDashScope(call('call_1', {'order_id': 'A1'}), answer('never sent'))
        turn = Turn(fake.model(), 'Check A1', tools=[order_tool(costly)], price=ModelPrice(Decimal(0), Decimal(0)),
                    limits=TurnLimits(turn_cost_cap=Decimal('0.4')))
        events = await collect(turn)
        self.assertEqual((of(events, 'error')[0].code, events[-1].status), ('budget_exceeded', 'incomplete'))
        self.assertEqual(len(fake.requests), 1)


class LocalApiTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        image = Path(self.directory.name) / 'photo.png'
        image.write_bytes(b'\x89PNG\r\n\x1a\n' + b'\x00' * 32)
        self.file_store = {'img_1': {'path': image, 'type': 'image', 'filename': 'photo.png'}}
        self.routes = []

    def make_client(self, fake, search=None, capabilities=ALL_CAPABILITIES):
        async def inspect(route):
            if isinstance(capabilities, Exception):
                raise capabilities
            return capabilities

        def factory(route):
            self.routes.append(route)
            return local_model(fake, can_think=route['can_think'])

        app = FastAPI()
        app.include_router(agent_router(lambda module: dict(LOCAL_ROUTE), self.file_store, instructions='Be brief.',
                                        registry=ToolRegistry([*BUILTIN_TOOLS, CHART_TOOL]),
                                        local_registry=ToolRegistry([(search or FakeSearch()).tool(), CHART_TOOL]),
                                        model_factory=factory, inspect_local=inspect))
        return TestClient(app)

    def turn(self, client, **body):
        with client.stream('POST', '/api/v1/agent', json={'messages': [{'role': 'user', 'content': 'Hi'}], **body}) as response:
            self.assertEqual(response.status_code, 200)
            return parse_sse(''.join(response.iter_text()))

    def test_a_local_turn_needs_no_api_key_and_gets_the_local_tools(self):
        fake = FakeDashScope(answer('Hello.'))
        with self.make_client(fake) as client:
            events = self.turn(client)
        self.assertEqual(kinds(events), ['message.start', 'text.delta', 'usage', 'message.end'])
        self.assertEqual(of(events, 'usage')[0].cost, 0.0)
        body = fake.requests[0]['body']
        self.assertEqual([(tool['type'], tool['name']) for tool in body['tools']], [('function', 'web_search'), ('function', 'create_chart')])
        self.assertTrue(self.routes[0]['can_think'])

    def test_tools_that_need_dashscope_are_named(self):
        with self.make_client(FakeDashScope()) as client:
            user = [{'role': 'user', 'content': 'Hi'}]
            response = client.post('/api/v1/agent', json={'messages': user, 'tools': ['web_search', 'run_code']})
            self.assertEqual(response.status_code, 400)
            self.assertIn('本机模型不能使用：代码运行', response.json()['detail'])
            self.assertEqual(client.post('/api/v1/agent', json={'messages': user, 'tools': ['nope']}).status_code, 400)

    def test_the_models_capabilities_are_checked(self):
        with self.make_client(FakeDashScope(), capabilities=['completion']) as client:
            response = client.post('/api/v1/agent', json={'messages': [{'role': 'user', 'content': 'Hi'}]})
            self.assertEqual(response.status_code, 400)
            self.assertIn('不支持工具调用', response.json()['detail'])
        with self.make_client(FakeDashScope(), capabilities=['embedding']) as client:
            response = client.post('/api/v1/agent', json={'messages': [{'role': 'user', 'content': 'Hi'}], 'tools': []})
            self.assertIn('不是对话模型', response.json()['detail'])
        with self.make_client(FakeDashScope(), capabilities=HTTPException(502, '无法连接本机 Ollama')) as client:
            self.assertEqual(client.post('/api/v1/agent', json={'messages': [{'role': 'user', 'content': 'Hi'}]}).status_code, 502)

        # Without thinking and vision: thinking stays off, and the image is not sent; the model still
        # sees the file list, so it can read the image with OCR.
        fake = FakeDashScope(answer('A photo.'))
        with self.make_client(fake, capabilities=['completion', 'tools']) as client:
            events = self.turn(client, files=['img_1'], thinking=True)
        self.assertEqual(events[-1].status, 'completed')
        body = fake.requests[0]['body']
        self.assertFalse(self.routes[-1]['can_think'])
        self.assertNotIn('reasoning', body)
        self.assertNotIn('input_image', json.dumps(body['input']))
        self.assertIn('img_1', body['instructions'])

    def test_ollama_capabilities_come_from_api_show(self):
        original = httpx.AsyncClient

        def answer_with(handler):
            return patch('agent.api.httpx.AsyncClient', side_effect=lambda *args, **kwargs: original(transport=httpx.MockTransport(handler)))

        seen = []

        def show(request):
            seen.append((str(request.url), json.loads(request.content)))
            return httpx.Response(200, json={'capabilities': ALL_CAPABILITIES})

        with answer_with(show):
            self.assertEqual(asyncio.run(ollama_capabilities(LOCAL_ROUTE)), ALL_CAPABILITIES)
        self.assertEqual(seen, [('http://127.0.0.1:11434/api/show', {'model': 'qwen3.5:4b'})])
        with answer_with(lambda request: httpx.Response(404, json={'error': "model 'qwen3.5:4b' not found"})):
            with self.assertRaises(HTTPException) as caught:
                asyncio.run(ollama_capabilities(LOCAL_ROUTE))
        self.assertEqual(caught.exception.status_code, 400)
        self.assertIn('没有模型 qwen3.5:4b', caught.exception.detail)

        def refuse(request):
            raise httpx.ConnectError('connection refused')

        with answer_with(refuse):
            with self.assertRaises(HTTPException) as caught:
                asyncio.run(ollama_capabilities(LOCAL_ROUTE))
        self.assertEqual(caught.exception.status_code, 502)

    def test_protocol_says_which_tools_local_models_can_use(self):
        with self.make_client(FakeDashScope()) as client:
            tools = client.get('/api/v1/agent/protocol').json()['tools']
        self.assertEqual({tool['name']: tool['local'] for tool in tools},
                         {'web_search': True, 'web_extract': False, 'run_code': False, 'search_images': False,
                          'find_similar_image': False, 'create_chart': True})


class LocalSettingsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def test_the_agent_may_use_ollama_but_dashscope_services_may_not(self):
        config = Configuration(self.root)
        data = config.public()
        data['modules']['agent'] = {'connection': 'ollama', 'model': 'qwen3.5:4b'}
        config.save(data)
        self.assertEqual(config.runtime('agent')['provider'], 'ollama')
        self.assertEqual(config.runtime('web_search')['model'], 'qwen4-35b-a3b')

        data = config.public()
        data['connections'].append({'id': 'other', 'name': 'Other', 'provider': 'compatible', 'base_url': 'https://api.example.com/v1'})
        for module, connection in (('agent', 'other'), ('web_search', 'ollama')):
            candidate = json.loads(json.dumps(data))
            candidate['modules'][module]['connection'] = connection
            with self.subTest(module), self.assertRaises(HTTPException) as caught:
                config.save(candidate)
            self.assertEqual(caught.exception.status_code, 400)

    def test_settings_saved_before_the_web_search_module_get_its_default(self):
        config = Configuration(self.root)
        config.save(config.public())
        stored = json.loads(config.path.read_text(encoding='utf-8'))
        del stored['modules']['web_search']
        config.path.write_text(json.dumps(stored, ensure_ascii=False), encoding='utf-8')

        reloaded = Configuration(self.root)
        self.assertEqual(reloaded.public()['modules']['web_search'], {'connection': 'bailian', 'model': 'qwen4-35b-a3b'})
        self.assertEqual(reloaded.save(reloaded.public())['revision'], 2)


if __name__ == '__main__':
    unittest.main()
