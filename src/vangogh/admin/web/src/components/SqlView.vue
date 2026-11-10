<template>
  <pre class="sql-view"><code v-html="highlighted" /></pre>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import Prism from 'prismjs'
import 'prismjs/components/prism-sql'

const props = defineProps<{ sql: string }>()

const highlighted = computed(() => {
  const raw = props.sql ?? ''
  if (!raw) return ''
  try {
    return Prism.highlight(raw, Prism.languages.sql, 'sql')
  } catch {
    // Prism 在极端语法下可能抛错；回退到纯文本避免渲染崩
    const div = document.createElement('div')
    div.textContent = raw
    return div.innerHTML
  }
})
</script>

<style scoped>
.sql-view {
  margin: 0;
  padding: 12px;
  background: #fafafa;
  border: 1px solid #ebeef5;
  border-radius: 4px;
  font-size: 12px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  white-space: pre-wrap;
  word-break: break-word;
  overflow-x: auto;
  line-height: 1.6;
  color: #303133;
}
.sql-view :deep(.token.keyword) {
  color: #6f42c1;
  font-weight: 600;
}
.sql-view :deep(.token.function) {
  color: #d73a49;
}
.sql-view :deep(.token.string) {
  color: #032f62;
}
.sql-view :deep(.token.number) {
  color: #005cc5;
}
.sql-view :deep(.token.operator),
.sql-view :deep(.token.punctuation) {
  color: #6a737d;
}
.sql-view :deep(.token.comment) {
  color: #6a737d;
  font-style: italic;
}
.sql-view :deep(.token.boolean),
.sql-view :deep(.token.null) {
  color: #005cc5;
}
</style>
