import test from 'node:test'
import assert from 'node:assert/strict'
import { AGENT_TOOLS, CLOUD_ONLY_CHOICES, SLASH_COMMANDS, applyAgentEvent, applyStepTask, choiceAvailable, formatCost, isLocalAgent, newAgentReply, parseSlashCommand, slashCommandHints, toolsFor, toolTitle, videoStepsToCheck } from './agentEvents.js'
import { CHART_URI_PREFIX } from './chart.js'

const apply = (reply, ...events) => { for (const event of events) applyAgentEvent(reply, event); return reply }

test('steps, progress, citations, artifacts and usage fold into the reply', () => {
  const reply = apply(newAgentReply(),
    { type: 'message.start', message_id: 'msg_1', protocol: 1, conversation_id: 'conv_1' },
    { type: 'reasoning.delta', text: 'Thinking.' },
    { type: 'step.start', step_id: 'call_1', tool: 'generate_video', label: '正在生成视频', input: { prompt: 'sea' } },
    { type: 'step.progress', step_id: 'call_1', progress: 0.4, detail: '正在生成，已用时 60 秒' },
    { type: 'citation', id: 'c1', source_type: 'document', title: 'report.pdf', file_id: 'doc1', page: 3, quote: 'Revenue grew.' },
    { type: 'artifact', artifact_id: 'a1', kind: 'video', uri: '/uploads/video_1.mp4', title: 'sea' },
    { type: 'artifact', artifact_id: 'a2', kind: 'image', uri: '/uploads/image_1.png', title: 'frame' },
    { type: 'step.end', step_id: 'call_1', status: 'completed', summary: '已生成 5 秒视频', citations: ['c1'], artifacts: ['a1', 'a2'], output: { video: '/uploads/video_1.mp4' } },
    { type: 'text.delta', text: 'Here it is.' },
    { type: 'usage', input_tokens: 100, output_tokens: 20, cost: 3.61, currency: 'CNY', requests: 2 },
    { type: 'message.end', message_id: 'msg_1', status: 'completed' })
  assert.equal(reply.turnId, 'msg_1')
  assert.equal(reply.conversationId, 'conv_1')
  assert.equal(reply.reasoning, 'Thinking.')
  assert.equal(reply.content, 'Here it is.')
  assert.deepEqual(reply.steps[0], { id: 'call_1', tool: 'generate_video', label: '正在生成视频', status: 'completed', summary: '已生成 5 秒视频',
    input: { prompt: 'sea' }, output: { video: '/uploads/video_1.mp4' }, progress: 1, detail: '正在生成，已用时 60 秒', citations: ['c1'], artifacts: ['a1', 'a2'] })
  assert.deepEqual(reply.citations[0], { id: 'c1', sourceType: 'document', title: 'report.pdf', url: null, fileId: 'doc1', page: 3, quote: 'Revenue grew.' })
  assert.deepEqual(reply.videos.map(video => video.url), ['/uploads/video_1.mp4'])
  assert.deepEqual(reply.images.map(image => image.url), ['/uploads/image_1.png'])
  assert.deepEqual(reply.usage, { inputTokens: 100, outputTokens: 20, requests: 2, cost: 3.61, currency: 'CNY' })
  assert.equal(reply.status, 'completed')
})

test('unanswered approvals expire with their step and errors are kept', () => {
  const reply = apply(newAgentReply(),
    { type: 'step.start', step_id: 'call_1', tool: 'generate_image', label: '正在生成图片' },
    { type: 'approval.required', approval_id: 'apr_1', step_id: 'call_1', tool: 'generate_image', arguments_summary: '{"n":1}', cost_estimate: { amount: 0.25, currency: 'CNY' } })
  assert.equal(reply.approvals[0].state, 'pending')
  assert.deepEqual(reply.approvals[0].cost, { amount: 0.25, currency: 'CNY' })
  assert.equal(reply.approvals[0].choices, null)  // A plain "approve" button.
  apply(reply, { type: 'step.start', step_id: 'call_2', tool: 'read_file', label: '正在读取文件' },
    { type: 'approval.required', approval_id: 'apr_2', step_id: 'call_2', tool: 'read_file', arguments_summary: '读取未授权位置的文件（只读）：\nD:\\a.txt', choices: ['always', 'session'] })
  assert.deepEqual(reply.approvals[1].choices, ['always', 'session'])
  assert.equal(reply.approvals[1].summary, '读取未授权位置的文件（只读）：\nD:\\a.txt')
  apply(reply, { type: 'step.end', step_id: 'call_1', status: 'declined', summary: '已拒绝执行此步骤', citations: [], artifacts: [] },
    { type: 'error', code: 'budget_exceeded', message: '本轮费用已达到上限（10.00 CNY）。', retryable: false },
    { type: 'message.end', message_id: 'msg_1', status: 'incomplete' })
  assert.equal(reply.approvals[0].state, 'expired')
  assert.equal(reply.approvals[1].state, 'expired')  // The turn ended before an answer.
  assert.equal(reply.steps[0].status, 'declined')
  assert.equal(reply.agentError.code, 'budget_exceeded')
  assert.equal(reply.status, 'incomplete')
})

test('large step output keeps only a preview', () => {
  const reply = apply(newAgentReply(), { type: 'step.start', step_id: 's1', tool: 'web_search', label: '正在联网搜索' },
    { type: 'step.end', step_id: 's1', status: 'completed', summary: 'done', citations: [], artifacts: [], output: 'x'.repeat(10000) })
  assert.equal(reply.steps[0].output.truncated, true)
  assert.equal(reply.steps[0].output.preview.length, 4000)
})

test('a chart artifact becomes a chart card, or a notice when it cannot be drawn', () => {
  const spec = { version: 1, chart_type: 'line', title: '访问量', categories: ['1月', '2月'], series: [{ name: '访问量', values: [3, 5] }], unit: '', caption: '' }
  const uri = CHART_URI_PREFIX + Buffer.from(JSON.stringify(spec)).toString('base64')
  const reply = apply(newAgentReply(), { type: 'step.start', step_id: 's1', tool: 'create_chart', label: '正在绘制图表' },
    { type: 'artifact', artifact_id: 'a1', kind: 'chart', uri, title: '访问量' },
    { type: 'artifact', artifact_id: 'a2', kind: 'chart', uri: `${CHART_URI_PREFIX}e30=`, title: 'broken' },
    { type: 'step.end', step_id: 's1', status: 'completed', summary: '已绘制图表：访问量', citations: [], artifacts: ['a1', 'a2'] })
  assert.deepEqual(reply.charts.map(item => [item.artifactId, item.title, item.spec?.type ?? null]), [['a1', '访问量', 'line'], ['a2', 'broken', null]])
  assert.deepEqual(reply.charts[0].spec.series, [{ name: '访问量', values: [3, 5] }])
  assert.deepEqual(reply.images, [])
})

test('tool menu, titles and costs', () => {
  assert.equal(toolsFor('auto'), null)
  assert.deepEqual(toolsFor('search'), ['web_search'])
  assert.deepEqual(toolsFor('video_gen'), ['generate_video'])
  assert.deepEqual(toolsFor('chart'), ['create_chart'])
  assert.equal(toolTitle('create_chart', 'en-US'), 'Chart')
  assert.equal(toolsFor('unknown'), null)
  assert.equal(toolTitle('search_documents'), '文档检索')
  assert.equal(toolTitle('generate_image', 'en-US'), 'Image generation')
  assert.equal(formatCost(3.6, 'CNY'), '3.60 元')
  assert.equal(formatCost(0.004, 'CNY', 'en-US'), '¥<0.01')
  assert.equal(formatCost(null, null), '')
})

test('a local Agent model cannot use the tools that run on DashScope', () => {
  const config = { connections: [{ id: 'bailian', provider: 'dashscope' }, { id: 'ollama', provider: 'ollama' }],
    modules: { agent: { connection: 'ollama', model: 'qwen3.5:4b' } } }
  assert.equal(isLocalAgent(config), true)
  assert.equal(isLocalAgent({ ...config, modules: { agent: { connection: 'bailian', model: 'qwen4-35b-a3b' } } }), false)
  assert.equal(isLocalAgent(null), false)
  for (const choice of ['auto', 'search', 'web_extract', 'chart', 'documents', 'image_gen', 'video_gen']) assert.equal(choiceAvailable(choice, true), true, choice)
  for (const choice of CLOUD_ONLY_CHOICES) {
    assert.ok(Object.hasOwn(AGENT_TOOLS, choice), choice)
    assert.equal(choiceAvailable(choice, true), false, choice)
    assert.equal(choiceAvailable(choice, false), true, choice)
  }
})

test('the file tools work with a local or a DashScope Agent model, with or without granted folders', () => {
  assert.deepEqual(toolsFor('files'), ['list_folder', 'read_file'])
  assert.equal(toolTitle('read_file'), '文件读取')
  assert.equal(toolTitle('list_folder', 'en-US'), 'Folder listing')
  assert.equal(choiceAvailable('files', true), true)
  assert.equal(choiceAvailable('files'), true)
})

test('video steps without a result are checked until the backend reports one', () => {
  const step = (id, status, extra = {}) => ({ id, tool: 'generate_video', status, summary: '', ...extra })
  const reply = { role: 'assistant', turnId: 'msg_1', videos: [], steps: [step('v1', 'cancelled'), step('v2', 'completed'), step('v3', 'failed', { settled: true }),
    { id: 's1', tool: 'web_search', status: 'cancelled' }] }
  const messages = [{ role: 'user', content: 'q' }, reply, { role: 'assistant', steps: [step('v4', 'running')] }]
  assert.deepEqual(videoStepsToCheck(messages).map(item => item.step.id), ['v1'])

  const [{ step: video }] = videoStepsToCheck(messages)
  assert.equal(applyStepTask(reply, video, { done: false }, 'en-US'), false)
  assert.equal(video.status, 'running')
  assert.equal(video.detail, 'Still rendering in the background')
  const done = { done: true, step_status: 'completed', summary: 'Generated a 5-second video', artifacts: [{ id: 'a2', kind: 'video', uri: '/uploads/v.mp4', title: '' }] }
  assert.equal(applyStepTask(reply, video, done), true)
  assert.equal(applyStepTask(reply, video, done), true)
  assert.deepEqual(reply.videos, [{ url: '/uploads/v.mp4', title: '', artifactId: 'a2' }])
  assert.deepEqual([video.status, video.summary, video.progress, video.detail, video.artifacts, video.settled],
    ['completed', 'Generated a 5-second video', 1, '', ['a2'], true])
  assert.deepEqual(videoStepsToCheck(messages), [])

  const never = step('v5', 'running')
  assert.equal(applyStepTask(reply, never, undefined), true)
  assert.deepEqual([never.status, never.settled], ['cancelled', true])
})

test('slash commands are read from the start of a message', () => {
  assert.deepEqual(parseSlashCommand('/search weather in Hangzhou'), { command: 'search', choice: 'search', text: 'weather in Hangzhou' })
  assert.deepEqual(parseSlashCommand(' /Image\na purple butterfly '), { command: 'image', choice: 'image_gen', text: 'a purple butterfly' })
  assert.deepEqual(parseSlashCommand('/video'), { command: 'video', choice: 'video_gen', text: '' })
  assert.equal(parseSlashCommand('/code 2 ** 10').choice, 'code')
  for (const text of ['/home/notes.txt', '/searching for', 'please /search this', '/chart 1 2 3', '', undefined]) assert.equal(parseSlashCommand(text), null, text)
  for (const choice of Object.values(SLASH_COMMANDS)) assert.ok(toolsFor(choice), choice)
  assert.deepEqual(slashCommandHints('/'), ['search', 'image', 'video', 'code'])
  assert.deepEqual(slashCommandHints('/S'), ['search'])
  assert.deepEqual(slashCommandHints('/search '), [])
  assert.deepEqual(slashCommandHints('search'), [])
})
