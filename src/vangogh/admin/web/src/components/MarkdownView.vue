<template>
  <div class="md-view" v-html="html" />
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { renderMarkdown } from '../utils/markdown'

const props = defineProps<{ value: string | null | undefined }>()

const html = computed(() => renderMarkdown(props.value))
</script>

<style scoped>
.md-view {
  line-height: 1.7;
  font-size: var(--ht-font-size-base);
  color: var(--ht-text-regular);
}
.md-view :deep(code) {
  background: var(--ht-code-bg);
  padding: 1px 6px;
  border-radius: 3px;
  font-family: var(--ht-font-mono);
  font-size: 0.92em;
}
.md-view :deep(pre.hljs) {
  background: var(--ht-code-bg);
  padding: var(--ht-space-3);
  border-radius: var(--ht-radius-sm);
  overflow-x: auto;
}
.md-view :deep(table) {
  border-collapse: collapse;
  margin: var(--ht-space-2) 0;
}
.md-view :deep(th),
.md-view :deep(td) {
  border: 1px solid var(--ht-card-border);
  padding: 4px 8px;
}
</style>
