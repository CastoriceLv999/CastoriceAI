<template>
  <div class="model-switcher">
    <template v-if="route">
      <span>{{ label }}</span>
      <select v-model="connection" :disabled="disabled || saving" aria-label="当前功能连接" @change="changeConnection">
        <option v-for="item in connections" :key="item.id" :value="item.id">{{ item.name }}</option>
      </select>
      <select v-if="local" v-model="model" :disabled="disabled || saving" aria-label="当前功能模型" @change="commit">
        <option v-if="model && !listed" :value="model">{{ model }}{{ application.models[connection] ? '（本机没有或不适用）' : '' }}</option>
        <option v-for="item in choices" :key="item.id" :value="item.id">{{ item.id }}</option>
      </select>
      <template v-else>
        <input v-model="model" :list="listId" :disabled="disabled || saving" aria-label="当前功能模型" @input="application.pendingRoutes[module]=true" @change="commit" placeholder="模型名称" />
        <datalist :id="listId"><option v-for="item in choices" :key="item.id" :value="item.id" /></datalist>
      </template>
      <button :disabled="disabled || saving" @click="refresh">刷新模型</button>
      <button v-if="application.pendingRoutes[module]" @click="cancel">取消切换</button>
    </template>
    <button @click="$emit('settings')">{{ route ? '详细设置' : '配置连接与模型' }}</button>
    <span v-if="error" class="error" role="alert">{{ error }}</span>
    <span v-else-if="notice" class="notice" role="status">{{ notice }}</span>
  </div>
</template>
<script setup>
import { computed, ref, watch } from 'vue'
import { application, connectionAllowed, pickModel, refreshModels, routeFor, saveApplicationSettings, suitableModels } from '../composables/useApplicationSettings.js'
const props = defineProps({ module: { type: String, default: 'chat' }, disabled: Boolean })
defineEmits(['settings'])
const route = computed(() => routeFor(props.module))
const labels = { chat: '聊天', vision: '图片理解', document: '文档回答', embedding: '文档检索', agent: 'Agent', image: '生图', video: '视频', search_image: '文字搜图', image_search: '以图搜图' }
const label = computed(() => labels[props.module])
const connections = computed(() => (application.config?.connections || []).filter(c => connectionAllowed(props.module, c)))
const connection = ref(''), model = ref(''), error = ref(''), notice = ref(''), saving = ref(false)
const listId = computed(() => 'quick-models-' + props.module)
const isLocal = id => application.config?.connections.find(c => c.id === id)?.provider === 'ollama'
const local = computed(() => isLocal(connection.value))
// The models on the chosen connection that suit this module (Ollama says what each model can do).
const choices = computed(() => suitableModels(props.module, application.models[connection.value] || []))
const listed = computed(() => choices.value.some(item => item.id === model.value))
const defaultModel = () => application.config?.default_models?.[props.module]
const noModel = () => `这个连接没有适合${label.value}的模型` + (props.module === 'agent' ? '（需要支持工具调用）' : '')
watch(route, value => {
  if (!value) return
  connection.value = value.connection; model.value = value.model; application.pendingRoutes[props.module] = false
  checkInstalled()
}, { immediate: true, deep: true })
watch(() => props.disabled, busy => { if (!busy) checkInstalled() })
// A local route must name an installed model that suits the module. If it does not, for example a
// cloud model name kept after switching connections, use one that does.
async function checkInstalled() {
  const saved = route.value
  if (!saved || !isLocal(saved.connection) || props.disabled || saving.value) return
  try { if (!application.models[saved.connection]) await refreshModels(saved.connection) } catch { return }
  if (route.value !== saved || application.pendingRoutes[props.module]) return
  const models = application.models[saved.connection]
  if (suitableModels(props.module, models).some(item => item.id === saved.model)) return
  const picked = pickModel(props.module, models, saved.model, defaultModel())
  if (!picked) { error.value = noModel(); return }
  model.value = picked
  if (await commit()) notice.value = (models.some(item => item.id === saved.model) ? `${saved.model} 不适合${label.value}` : `本机没有 ${saved.model}`) + `，已改用 ${picked}`
}
async function commit() {
  if (!route.value || !model.value.trim() || props.disabled) return false
  error.value = ''; notice.value = ''; saving.value = true
  try {
    const target = application.config.connections.find(c => c.id === connection.value)
    const previous = application.config.connections.find(c => c.id === route.value.connection)
    if (previous?.provider === 'ollama' && target?.provider !== 'ollama' && !window.confirm('切换到云端后，后续请求会发送当前对话及相关附件。是否继续？')) { cancel(); return false }
    const candidate = JSON.parse(JSON.stringify(application.config))
    candidate.modules[props.module] = { connection: connection.value, model: model.value.trim() }
    await saveApplicationSettings(candidate)
    application.pendingRoutes[props.module] = false
    return true
  } catch (e) { error.value = e.message; return false } finally { saving.value = false }
}
function cancel() { connection.value=route.value.connection;model.value=route.value.model;application.pendingRoutes[props.module]=false;error.value='' }
// Choosing another connection reads its models and switches to one that suits this module.
async function changeConnection() {
  const chosen = connection.value
  application.pendingRoutes[props.module] = true; error.value = ''; notice.value = ''
  let models
  try { models = (await refreshModels(chosen)).models } catch (e) { if (connection.value === chosen) { model.value = ''; error.value = e.message } return }
  if (connection.value !== chosen) return
  model.value = pickModel(props.module, models, model.value, defaultModel())
  if (!model.value) { error.value = noModel(); return }
  await commit()
}
async function refresh() { try { await refreshModels(connection.value); error.value = '' } catch (e) { error.value = e.message } }
</script>
<style scoped>
.model-switcher{display:flex;align-items:center;gap:8px;flex-wrap:wrap;color:#ddcff3;font-size:13px}.model-switcher input,.model-switcher select,.model-switcher button{background:#1b1530;color:inherit;border:1px solid #655080;border-radius:10px;padding:7px;max-width:240px}.error{color:#ffb6bd}.notice{opacity:.85}.model-switcher button{cursor:pointer}
</style>
