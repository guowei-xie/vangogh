<template>
  <CodeEditor
    :model-value="value"
    :language="language"
    :height="height"
    :minimap="false"
    word-wrap="on"
    :read-only="true"
    :show-actions="true"
    @update:model-value="() => {}"
  />
</template>

<script setup lang="ts">
import CodeEditor from './CodeEditor.vue'

/**
 * 只读代码块：CodeEditor 的薄封装，统一外层使用语义。
 * 适合在详情页展示 SQL / JSON / Markdown 等长文本。
 */
withDefaults(
  defineProps<{
    value: string
    language?: string
    height?: string
  }>(),
  { language: 'plaintext', height: '240px' },
)
</script>
