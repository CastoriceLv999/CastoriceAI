// Agent event protocol v1 (castorice_backend/agent/events.py), served by POST /api/v1/agent.
// Each Server-Sent Event carries one typed event; applyAgentEvent folds them into the reply
// message that the conversation shows and saves.
import { decodeChart } from './chart.js'

// The tool menu on the Agent page -> tool names for the request (null: the agent chooses).
export const AGENT_TOOLS = Object.freeze({
  auto: null,
  search: ['web_search'],
  web_extract: ['web_extract'],
  code: ['run_code'],
  chart: ['create_chart'],
  search_image: ['search_images'],
  image_search: ['find_similar_image'],
  documents: ['search_documents'],
  files: ['list_folder', 'read_file'],
  image_gen: ['generate_image'],
  video_gen: ['generate_video'],
})

// Choices whose tools run on DashScope's servers, inside a DashScope model's response. An Agent on a
// local (Ollama) model cannot use them. Web search and page reading work with every Agent model: they
// send the work to the DashScope model chosen as "联网搜索" in the settings.
export const CLOUD_ONLY_CHOICES = Object.freeze(['code', 'search_image', 'image_search'])

export const AGENT_TOOL_CHOICES = Object.freeze([
  ['auto', '智能选择', 'Auto'], ['search', '联网搜索', 'Web search'], ['web_extract', '网页读取', 'Read web pages'],
  ['code', '代码工具', 'Code'], ['chart', '绘制图表', 'Chart'], ['search_image', '文字搜图', 'Image search'], ['image_search', '以图搜图', 'Similar images'],
  ['documents', '文档检索', 'Documents'], ['files', '本机文件', 'My files'], ['image_gen', '生成图片', 'Generate images'],
  ['video_gen', '生成视频', 'Generate a video'],
])

const TOOL_TITLES = {
  web_search: ['联网搜索', 'Web search'], web_extract: ['网页读取', 'Web page reading'], run_code: ['代码运行', 'Code execution'],
  search_images: ['图片搜索', 'Image search'], find_similar_image: ['以图搜图', 'Similar image search'],
  search_documents: ['文档检索', 'Document search'], ocr_image: ['图片文字识别', 'Image text recognition'],
  generate_image: ['图片生成', 'Image generation'], generate_video: ['视频生成', 'Video generation'],
  create_chart: ['图表绘制', 'Chart'], list_folder: ['文件夹浏览', 'Folder listing'], read_file: ['文件读取', 'File reading'],
}

const MAX_SAVED_OUTPUT = 4000

// Slash commands choose the tool for one message on the Agent page: "/search weather in Hangzhou tomorrow".
export const SLASH_COMMANDS = Object.freeze({ search: 'search', image: 'image_gen', video: 'video_gen', code: 'code' })

// "/search some text" -> { command: 'search', choice: 'search', text: 'some text' }; null when the text does not
// start with a command (a path such as "/home/notes.txt" does not).
export function parseSlashCommand(text) {
  const match = /^\/([a-z]+)(?:\s+([\s\S]*))?$/i.exec(String(text ?? '').trim())
  const command = match?.[1].toLowerCase()
  if (!command || !Object.hasOwn(SLASH_COMMANDS, command)) return null
  return { command, choice: SLASH_COMMANDS[command], text: (match[2] ?? '').trim() }
}

// While the first word is typed, the commands it could become: "/se" -> ['search'], "/" -> all of them.
export function slashCommandHints(text) {
  const match = /^\/([a-z]*)$/i.exec(String(text ?? ''))
  return match ? Object.keys(SLASH_COMMANDS).filter(command => command.startsWith(match[1].toLowerCase())) : []
}

export function toolsFor(choice) {
  return Object.hasOwn(AGENT_TOOLS, choice) ? AGENT_TOOLS[choice] : null
}

export function choiceAvailable(choice, localAgent = false) {
  return !localAgent || !CLOUD_ONLY_CHOICES.includes(choice)
}

// Whether the settings (GET /api/settings) give the Agent a model on the local Ollama server.
export function isLocalAgent(config) {
  const route = config?.modules?.agent
  return config?.connections?.find(connection => connection.id === route?.connection)?.provider === 'ollama'
}

export function toolTitle(tool, lang = 'zh-CN') {
  const titles = TOOL_TITLES[tool]
  return titles ? titles[lang === 'en-US' ? 1 : 0] : tool
}

export function newAgentReply() {
  return {
    id: crypto.randomUUID(), createdAt: Date.now(), role: 'assistant', content: '', reasoning: '',
    images: [], videos: [], charts: [], steps: [], citations: [], approvals: [], usage: null, agentError: null,
    status: 'running', turnId: null, conversationId: null,
  }
}

// Large step outputs (search results) stay in the backend's database; the browser keeps a preview.
function compact(value) {
  if (value === null || value === undefined) return null
  const text = typeof value === 'string' ? value : JSON.stringify(value)
  if (text.length <= MAX_SAVED_OUTPUT) return value
  return { truncated: true, preview: text.slice(0, MAX_SAVED_OUTPUT) }
}

export function applyAgentEvent(reply, event) {
  const step = id => reply.steps.find(item => item.id === id)
  switch (event.type) {
    case 'message.start':
      reply.turnId = event.message_id
      reply.conversationId = event.conversation_id ?? null
      break
    case 'text.delta':
      reply.content += event.text
      break
    case 'reasoning.delta':
      reply.reasoning += event.text
      break
    case 'step.start':
      reply.steps.push({ id: event.step_id, tool: event.tool, label: event.label, status: 'running', summary: '',
        input: compact(event.input), output: null, progress: null, detail: '', citations: [], artifacts: [] })
      break
    case 'step.progress': {
      const item = step(event.step_id)
      if (item) Object.assign(item, { progress: event.progress, detail: event.detail })
      break
    }
    case 'approval.required':
      // `choices` ('always', 'session') replace the plain "approve" button, as for folders the Agent may not read yet.
      reply.approvals.push({ id: event.approval_id, stepId: event.step_id, tool: event.tool,
        summary: event.arguments_summary, cost: event.cost_estimate ?? null, choices: event.choices ?? null, state: 'pending', error: '' })
      break
    case 'citation':
      reply.citations.push({ id: event.id, sourceType: event.source_type, title: event.title, url: event.url ?? null,
        fileId: event.file_id ?? null, page: event.page ?? null, quote: event.quote ?? null })
      break
    case 'artifact':
      if (event.kind === 'image') reply.images.push({ url: event.uri, title: event.title, artifactId: event.artifact_id })
      else if (event.kind === 'video') reply.videos.push({ url: event.uri, title: event.title, artifactId: event.artifact_id })
      // A chart's URI holds its data; null when it cannot be drawn, so the card can say so.
      else if (event.kind === 'chart') (reply.charts ||= []).push({ title: event.title, artifactId: event.artifact_id, spec: decodeChart(event.uri) })
      break
    case 'step.end': {
      const item = step(event.step_id)
      if (!item) break
      Object.assign(item, { status: event.status, summary: event.summary, citations: event.citations, artifacts: event.artifacts,
        input: event.input == null ? item.input : compact(event.input), output: compact(event.output) })
      if (event.status === 'completed') item.progress = 1
      for (const approval of reply.approvals) {
        if (approval.stepId === event.step_id && ['pending', 'sending'].includes(approval.state)) approval.state = 'expired'
      }
      break
    }
    case 'usage':
      reply.usage = { inputTokens: event.input_tokens, outputTokens: event.output_tokens, requests: event.requests,
        cost: event.cost ?? null, currency: event.currency ?? null }
      break
    case 'error':
      reply.agentError = { code: event.code, message: event.message, retryable: !!event.retryable }
      break
    case 'message.end':
      reply.status = event.status
      for (const approval of reply.approvals) if (['pending', 'sending'].includes(approval.state)) approval.state = 'expired'
      break
  }
  return reply
}

// A video can finish after its turn stopped (the page reloaded, the turn was stopped, the backend
// restarted). The backend keeps following it and stores it with the turn; the page asks
// GET /api/v1/agent/{turnId}/tasks about each video step that does not show a result yet.
export function videoStepsToCheck(messages) {
  return messages.flatMap(message => message.role === 'assistant' && message.turnId
    ? (message.steps || []).filter(step => step.tool === 'generate_video' && step.status !== 'completed' && !step.settled)
      .map(step => ({ message, step }))
    : [])
}

// Folds the backend's report on a step's task into the reply; true once nothing more will change.
export function applyStepTask(reply, step, task, lang = 'zh-CN') {
  if (!task) {  // No task was started: the step was declined, or stopped before the video was requested.
    Object.assign(step, { settled: true, status: step.status === 'running' ? 'cancelled' : step.status })
    return true
  }
  if (!task.done) {
    Object.assign(step, { status: 'running', progress: null, detail: lang === 'en-US' ? 'Still rendering in the background' : '仍在后台生成' })
    return false
  }
  Object.assign(step, { settled: true, status: task.step_status || step.status, summary: task.summary ?? step.summary, detail: '',
    artifacts: task.artifacts.map(item => item.id) })
  if (step.status === 'completed') step.progress = 1
  for (const artifact of task.artifacts) {
    if (artifact.kind === 'video' && !reply.videos?.some(video => video.url === artifact.uri)) {
      (reply.videos ||= []).push({ url: artifact.uri, title: artifact.title, artifactId: artifact.id })
    }
  }
  return true
}

export function formatCost(amount, currency, lang = 'zh-CN') {
  if (amount === null || amount === undefined) return ''
  const value = amount < 0.01 && amount > 0 ? '<0.01' : amount.toFixed(2)
  if (currency && currency !== 'CNY') return `${value} ${currency}`
  return lang === 'en-US' ? `¥${value}` : `${value} 元`
}
