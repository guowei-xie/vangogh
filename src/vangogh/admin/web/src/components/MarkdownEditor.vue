<template>
  <div class="md-editor">
    <div class="md-editor__toolbar">
      <el-segmented v-model="mode" :options="modeOptions" size="small" />
      <div class="md-editor__spacer" />
      <span class="md-editor__hint">支持 Markdown · 代码块用 ``` lang</span>
    </div>
    <div v-if="mode === 'edit'" class="md-editor__pane">
      <PlainTextarea
        :model-value="modelValue"
        :min-rows="minRows"
        :max-rows="maxRows"
        @update:model-value="(v: string) => $emit('update:modelValue', v)"
      />
    </div>
    <div v-else class="md-editor__pane md-editor__preview" v-html="html" />
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { renderMarkdown } from '../utils/markdown'
import PlainTextarea from './PlainTextarea.vue'

const props = withDefaults(
  defineProps<{
    modelValue: string
    minRows?: number
    maxRows?: number
  }>(),
  { minRows: 10, maxRows: 30 },
)

defineEmits<{
  (e: 'update:modelValue', v: string): void
}>()

const mode = ref<'edit' | 'preview'>('edit')
const modeOptions = [
  { label: '编辑', value: 'edit' },
  { label: '预览', value: 'preview' },
]

const html = computed(() => renderMarkdown(props.modelValue))
</script>

<style scoped>
.md-editor {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--ht-code-border);
  border-radius: var(--ht-radius-sm);
  overflow: hidden;
  background: var(--ht-card-bg);
  width: 100%;
}
.md-editor__toolbar {
  display: flex;
  align-items: center;
  gap: var(--ht-space-2);
  padding: 6px var(--ht-space-3);
  background: var(--el-fill-color-light);
  border-bottom: 1px solid var(--ht-card-border);
}
.md-editor__spacer {
  flex: 1;
}
.md-editor__hint {
  color: var(--ht-text-muted);
  font-size: var(--ht-font-size-xs);
}
.md-editor__pane {
  min-height: 0;
  overflow: auto;
}
.md-editor__pane :deep(.el-textarea__inner) {
  border: 0;
  border-radius: 0;
  box-shadow: none;
  background: var(--ht-card-bg);
}
.md-editor__preview {
  padding: var(--ht-space-4);
  background: var(--ht-card-bg);
  color: var(--ht-text-regular);
  line-height: 1.7;
  font-size: var(--ht-font-size-base);
  min-height: 200px;
}
.md-editor__preview :deep(h1),
.md-editor__preview :deep(h2),
.md-editor__preview :deep(h3) {
  margin-top: var(--ht-space-4);
}
.md-editor__preview :deep(code) {
  background: var(--ht-code-bg);
  padding: 1px 6px;
  border-radius: 3px;
  font-family: var(--ht-font-mono);
  font-size: 0.92em;
}
.md-editor__preview :deep(pre.hljs) {
  background: var(--ht-code-bg);
  padding: var(--ht-space-3);
  border-radius: var(--ht-radius-sm);
  overflow-x: auto;
}
.md-editor__preview :deep(table) {
  border-collapse: collapse;
  margin: var(--ht-space-2) 0;
}
.md-editor__preview :deep(th),
.md-editor__preview :deep(td) {
  border: 1px solid var(--ht-card-border);
  padding: 4px 8px;
}
</style>
