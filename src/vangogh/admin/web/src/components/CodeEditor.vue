<template>
  <div class="ht-code-editor" :class="{ readonly: readOnly }" :style="{ height }">
    <div ref="container" class="ht-code-editor__host" />
    <div v-if="showActions" class="ht-code-editor__actions">
      <el-button link size="small" :icon="CopyDocument" @click="copy">复制</el-button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as monaco from 'monaco-editor'
import { ElMessage } from 'element-plus'
import { CopyDocument } from '@element-plus/icons-vue'
import { usePreferencesStore } from '../stores/preferences'
import { ensureMonacoEnv } from '../utils/monacoEnv'
import { copyText } from '../utils/clipboard'

/**
 * 轻量 Monaco 封装。
 *
 * - 仅暴露最常用 props：modelValue / language / readOnly / height / minimap / wordWrap
 * - 主题跟随偏好 store (light → vs / dark → vs-dark)
 * - 通过 v-model 双向绑定，外部修改也会同步进编辑器
 */

const props = withDefaults(
  defineProps<{
    modelValue: string
    language?: string
    readOnly?: boolean
    height?: string
    minimap?: boolean
    wordWrap?: 'on' | 'off' | 'wordWrapColumn' | 'bounded'
    showActions?: boolean
  }>(),
  {
    language: 'plaintext',
    readOnly: false,
    height: '320px',
    minimap: false,
    wordWrap: 'on',
    showActions: true,
  },
)

const emit = defineEmits<{
  (e: 'update:modelValue', v: string): void
}>()

const container = ref<HTMLDivElement | null>(null)
const prefs = usePreferencesStore()

let editor: monaco.editor.IStandaloneCodeEditor | null = null
let updatingFromProp = false

const monacoTheme = computed(() => (prefs.resolvedTheme === 'dark' ? 'vs-dark' : 'vs'))

onMounted(() => {
  ensureMonacoEnv()
  if (!container.value) return

  editor = monaco.editor.create(container.value, {
    value: props.modelValue ?? '',
    language: props.language,
    readOnly: props.readOnly,
    theme: monacoTheme.value,
    minimap: { enabled: props.minimap },
    automaticLayout: true,
    fontSize: 13,
    // Monaco 的字宽测量走 canvas，不解析 CSS 变量；必须传字面量字体栈，
    // 否则缩进/换行会按错误的字符宽度对齐。保持与 tokens.css --ht-font-mono 同步。
    fontFamily:
      "'JetBrains Mono', 'SFMono-Regular', Menlo, Monaco, Consolas, 'Liberation Mono', 'Courier New', monospace",
    scrollBeyondLastLine: false,
    wordWrap: props.wordWrap,
    smoothScrolling: true,
    tabSize: 2,
    renderLineHighlight: 'line',
  })

  editor.onDidChangeModelContent(() => {
    if (updatingFromProp) return
    emit('update:modelValue', editor!.getValue())
  })
})

watch(
  () => props.modelValue,
  (v) => {
    if (!editor) return
    if (v === editor.getValue()) return
    updatingFromProp = true
    editor.setValue(v ?? '')
    updatingFromProp = false
  },
)

watch(
  () => props.language,
  (lang) => {
    if (!editor) return
    const model = editor.getModel()
    if (model) monaco.editor.setModelLanguage(model, lang)
  },
)

watch(
  () => props.readOnly,
  (ro) => {
    editor?.updateOptions({ readOnly: ro })
  },
)

watch(monacoTheme, (t) => {
  monaco.editor.setTheme(t)
})

onBeforeUnmount(() => {
  editor?.dispose()
  editor = null
})

async function copy() {
  try {
    await copyText(editor?.getValue() ?? '')
    ElMessage.success('已复制')
  } catch {
    ElMessage.warning('复制失败，请手动选择')
  }
}
</script>

<style scoped>
.ht-code-editor {
  position: relative;
  border: 1px solid var(--ht-code-border);
  border-radius: var(--ht-radius-sm);
  overflow: hidden;
  background: var(--ht-code-bg);
}
.ht-code-editor__host {
  width: 100%;
  height: 100%;
}
.ht-code-editor__actions {
  position: absolute;
  top: 4px;
  right: 8px;
  z-index: 2;
  background: transparent;
}
</style>
