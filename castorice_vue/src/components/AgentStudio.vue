<template>
  <div class="agent-conversation">
    <ChatInput v-model="draft" @send="!externalDisabled && handleSend($event)" @upload="handleUpload" @stop="stop"
      :disabled="externalDisabled" :can-stop="isProcessing" :is-uploading="isUploading" :placeholder="placeholderText" />
    <div v-if="commandHints.length" class="command-hints" :aria-label="t('commands')">
      <button v-for="hint in commandHints" :key="hint.command" type="button" :disabled="!hint.available" @click="draft = `/${hint.command} `">
        <code>/{{ hint.command }}</code> {{ hint.label }}<template v-if="!hint.available"> · {{ t('needsCloud') }}</template>
      </button>
    </div>
    <div v-if="refItems.length" class="agent-attachments">
      <div v-for="(item, index) in refItems" :key="item.file_id" class="agent-attachment">
        <button v-if="item.type === 'image'" @click="openPreview(item.url)" :aria-label="item.filename"><img :src="item.url" :alt="item.filename" /></button>
        <span v-else class="agent-document" :title="item.filename">▧ {{ item.filename }}</span>
        <button :disabled="isProcessing" @click="removeRef(index)" :aria-label="t('removeAttachment')">×</button>
      </div>
    </div>
    <p v-if="saveError" class="save-warning" role="alert">{{ saveError }}</p>
    <p v-if="notice || uploadError" class="save-warning" role="status">{{ uploadError || notice }}</p>
    <ChatArea v-model:messages="messages" :streaming-msg="streamingMsg" :busy="isProcessing" :can-restore="!!backup"
      @edit-message="editMessage" @regenerate="regenerate" @restore-previous="restorePrevious" @approve="approve" />
  </div>
</template>

<script setup>
import { ref, computed, inject, watch } from 'vue'
import ChatInput from './ChatInput.vue'
import ChatArea from './ChatArea.vue'
import { useConversation } from '../composables/useConversation.js'
import { application, loadApplicationSettings } from '../composables/useApplicationSettings.js'
import { AGENT_TOOL_CHOICES, SLASH_COMMANDS, choiceAvailable, isLocalAgent, slashCommandHints } from '../utils/agentEvents.js'

const props = defineProps({
  externalDisabled: Boolean,
  agentTool: { type: String, default: 'auto' }
})

const emit = defineEmits(['session-update', 'busy-change'])

const currentLang = inject('currentLang', ref('zh-CN'))
const preview = inject('imagePreview')

const MAX_IMAGES = 3
const MAX_DOCUMENTS = 10

const i18n = {
  'zh-CN': {
    placeholderAuto: '描述你的需求，例如：总结上传的文档，或计算 123 的 21 次方。输入 / 可指定工具……',
    placeholderSearch: '输入搜索关键词，例如：杭州明天天气……',
    placeholderWeb_extract: '输入需要读取的网页或主题，例如：阿里云百炼代码解释器文档……',
    placeholderCode: '输入编程或计算需求，例如：用 Python 绘制正弦曲线并解释原理……',
    placeholderChart: '给出数据并说明要画什么，例如：把这四个季度的营收画成柱状图……',
    placeholderSearch_image: '描述想找的图片，例如：适合做 PPT 封面的科技感背景图……',
    placeholderImage_search: '上传参考图并描述需求，例如：找与这张图相似风格的风景图……',
    placeholderDocuments: '上传文档后提问，例如：这份报告的主要结论是什么？',
    placeholderFiles: '询问本机上的文件，例如：找出 D:\\资料 中最新的报告并总结要点。未授权的位置会先请你确认……',
    placeholderImage_gen: '描述想生成的图片，例如：月光下的紫色蝴蝶花海……',
    placeholderVideo_gen: '描述想生成的视频，例如：蝴蝶飞过花海的 5 秒镜头……',
    placeholderBusy: '回复进行中：现在发送的消息会在下一步前交给模型',
    removeAttachment: '移除附件',
    commands: '命令',
    needsCloud: '需要百炼模型',
    tooManyImages: `图片最多 ${MAX_IMAGES} 张`,
    tooManyDocuments: `文档最多 ${MAX_DOCUMENTS} 个`,
    noVideo: 'Agent 暂不支持视频附件',
    uploadFailed: '上传失败：'
  },
  'en-US': {
    placeholderAuto: 'Describe what you need, e.g. summarize the uploaded document, or calculate 123^21. Type / to choose a tool…',
    placeholderSearch: 'Enter search keywords, e.g. weather in Hangzhou tomorrow…',
    placeholderWeb_extract: 'Enter a web page or topic to read, e.g. Bailian code interpreter docs…',
    placeholderCode: 'Enter coding or calculation needs, e.g. plot a sine wave in Python…',
    placeholderChart: 'Give the numbers and say what to chart, e.g. these four quarterly revenues as bars…',
    placeholderSearch_image: 'Describe the image you want, e.g. tech background for a PPT cover…',
    placeholderImage_search: 'Upload a reference image and describe, e.g. find similar landscape photos…',
    placeholderDocuments: 'Upload a document and ask, e.g. what are the main conclusions of this report?',
    placeholderFiles: 'Ask about files on this computer, e.g. summarize the newest report in D:\\Reports. Folders not granted in Settings need your approval…',
    placeholderImage_gen: 'Describe the image to generate, e.g. purple butterflies over a moonlit flower sea…',
    placeholderVideo_gen: 'Describe the video to generate, e.g. a 5-second shot of butterflies over flowers…',
    placeholderBusy: 'A reply is running: a message sent now reaches the model before its next step',
    removeAttachment: 'Remove attachment',
    commands: 'Commands',
    needsCloud: 'needs a DashScope model',
    tooManyImages: `Up to ${MAX_IMAGES} images`,
    tooManyDocuments: `Up to ${MAX_DOCUMENTS} documents`,
    noVideo: 'The agent does not accept video attachments yet',
    uploadFailed: 'Upload failed: '
  }
}

const t = (key) => i18n[currentLang.value]?.[key] || i18n['zh-CN'][key]

const placeholderText = computed(() => {
  if (isProcessing.value) return t('placeholderBusy')
  const key = `placeholder${props.agentTool.charAt(0).toUpperCase() + props.agentTool.slice(1)}`
  return i18n[currentLang.value]?.[key] || i18n['zh-CN'][key] || t('placeholderAuto')
})

// ==================== 核心状态 ====================
const {
  messages, attachments: refItems, draft, backup, streamingMsg, isBusy: isProcessing, saveError, notice,
  send: handleSend, decide, editMessage, regenerate, restorePrevious, loadSession, clear: clearSession, stop
} = useConversation({ storageKey: 'castorice_active_agent_v1', agent: true,
  settings: () => ({ tool: props.agentTool, language: currentLang.value, localAgent: isLocalAgent(application.config) }) })
const isUploading = ref(false)
const uploadError = ref('')

// Typing "/" lists the slash commands; each chooses the tool for that message.
const commandHints = computed(() => slashCommandHints(draft.value).map(command => {
  const choice = AGENT_TOOL_CHOICES.find(item => item[0] === SLASH_COMMANDS[command])
  return { command, label: choice[currentLang.value === 'en-US' ? 2 : 1], available: choiceAvailable(choice[0], isLocalAgent(application.config)) }
}))

// "Always allow" saved a folder in the settings before answering; reload them so the settings page shows it.
async function approve({ approvalId, approved, scope }) {
  if (await decide(approvalId, approved, scope) === 'always') loadApplicationSettings()
}

const openPreview = url => preview?.value?.open?.(url)
watch(messages, value => emit('session-update', { messages: value, lastTool: value.findLast(message => message.role === 'user')?.agentTool || props.agentTool }), { deep: true, immediate: true })
watch(isProcessing, value => emit('busy-change', value))

// ==================== 文件上传 ====================
// Images go to the model with the question; documents can be searched by the agent for the rest of the conversation.
const handleUpload = async (files) => {
  uploadError.value = ''
  isUploading.value = true
  try {
    for (const file of files) {
      const formData = new FormData()
      formData.append('file', file)
      try {
        const res = await fetch('/api/upload', { method: 'POST', body: formData })
        const data = await res.json().catch(() => ({}))
        if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${res.status}`)
        const count = type => refItems.value.filter(item => item.type === type).length
        if (data.type === 'video') uploadError.value = t('noVideo')
        else if (data.type === 'image' && count('image') >= MAX_IMAGES) uploadError.value = t('tooManyImages')
        else if (data.type === 'text' && count('text') >= MAX_DOCUMENTS) uploadError.value = t('tooManyDocuments')
        else refItems.value.push(data)
      } catch (e) {
        uploadError.value = t('uploadFailed') + e.message
      }
    }
  } finally {
    isUploading.value = false
  }
}

const removeRef = (idx) => {
  refItems.value.splice(idx, 1)
}

defineExpose({ loadSession, clearSession })
</script>

<style scoped>
.agent-conversation { min-width: 0; }
.command-hints { display: flex; flex-wrap: wrap; gap: 8px; margin: -12px 0 12px; }
.command-hints button { border: 1px solid rgba(255,255,255,.25); border-radius: 10px; padding: 4px 10px; background: #1d183bd9; color: #e4dcf3; font-size: 13px; cursor: pointer; }
.command-hints button:hover:not(:disabled) { border-color: rgba(255,255,255,.6); }
.command-hints button:disabled { opacity: .5; cursor: not-allowed; }
.command-hints code { color: #d9c8ff; }
.agent-attachments { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 12px; }
.agent-attachment { display: flex; gap: 4px; align-items: center; border-radius: 10px; padding: 5px; background: #1d183bd9; }
.agent-attachment button { border: 0; background: transparent; color: #eee; cursor: pointer; }
.agent-attachment img { width: 60px; height: 50px; object-fit: cover; border-radius: 6px; }
.agent-document { max-width: 220px; padding: 0 6px; overflow: hidden; color: #e4dcf3; font-size: 13px; white-space: nowrap; text-overflow: ellipsis; }
</style>
