<template>
  <div class="ht-code-diff" :style="{ height }">
    <div ref="container" class="ht-code-diff__host" />
  </div>
</template>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch, computed } from 'vue'
import * as monaco from 'monaco-editor'
import { usePreferencesStore } from '../stores/preferences'
import { ensureMonacoEnv } from '../utils/monacoEnv'

/**
 * Monaco DiffEditor 封装。左 = base，右 = revision。
 * - language 决定语法高亮（sql / json / markdown / python / plaintext）
 * - inline=true 时切到上下展示，适合窄场景
 */
const props = withDefaults(
  defineProps<{
    base: string
    current: string
    language?: string
    height?: string
    inline?: boolean
    readOnly?: boolean
  }>(),
  {
    language: 'plaintext',
    height: '220px',
    inline: false,
    readOnly: true,
  },
)

const container = ref<HTMLDivElement | null>(null)
const prefs = usePreferencesStore()

let diffEditor: monaco.editor.IStandaloneDiffEditor | null = null
let originalModel: monaco.editor.ITextModel | null = null
let modifiedModel: monaco.editor.ITextModel | null = null

const monacoTheme = computed(() => (prefs.resolvedTheme === 'dark' ? 'vs-dark' : 'vs'))

onMounted(() => {
  ensureMonacoEnv()
  if (!container.value) return

  originalModel = monaco.editor.createModel(props.base ?? '', props.language)
  modifiedModel = monaco.editor.createModel(props.current ?? '', props.language)

  diffEditor = monaco.editor.createDiffEditor(container.value, {
    theme: monacoTheme.value,
    automaticLayout: true,
    readOnly: props.readOnly,
    renderSideBySide: !props.inline,
    fontSize: 13,
    fontFamily: 'var(--ht-font-mono)',
    minimap: { enabled: false },
    scrollBeyondLastLine: false,
    renderOverviewRuler: false,
    diffWordWrap: 'on',
    wordWrap: 'on',
    ignoreTrimWhitespace: false,
  })
  diffEditor.setModel({ original: originalModel, modified: modifiedModel })
})

watch(
  () => props.base,
  (v) => {
    if (originalModel && v !== originalModel.getValue()) originalModel.setValue(v ?? '')
  },
)
watch(
  () => props.current,
  (v) => {
    if (modifiedModel && v !== modifiedModel.getValue()) modifiedModel.setValue(v ?? '')
  },
)
watch(
  () => props.language,
  (lang) => {
    if (originalModel) monaco.editor.setModelLanguage(originalModel, lang)
    if (modifiedModel) monaco.editor.setModelLanguage(modifiedModel, lang)
  },
)
watch(
  () => props.inline,
  (v) => diffEditor?.updateOptions({ renderSideBySide: !v }),
)
watch(monacoTheme, (t) => monaco.editor.setTheme(t))

onBeforeUnmount(() => {
  diffEditor?.dispose()
  diffEditor = null
  originalModel?.dispose()
  modifiedModel?.dispose()
  originalModel = null
  modifiedModel = null
})
</script>

<style scoped>
.ht-code-diff {
  border: 1px solid var(--ht-code-border);
  border-radius: var(--ht-radius-sm);
  overflow: hidden;
}
.ht-code-diff__host {
  width: 100%;
  height: 100%;
}
</style>
