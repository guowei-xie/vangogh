<template>
  <span v-if="sev" class="ag-sev" :class="`ag-sev--${sev}`" />
</template>

<script setup lang="ts">
import type { Severity } from '../../api/assetGraph'

/** 治理问题的严重度小方块（左栏问题列表、范围名单共用） */
defineProps<{ sev: Severity | null }>()
</script>

<style scoped>
.ag-sev {
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 2px;
  background: var(--ht-graph-issue-info);
}
.ag-sev--error {
  background: var(--ht-graph-issue-error);
}
.ag-sev--warn {
  background: var(--ht-graph-issue-warn);
}
</style>
