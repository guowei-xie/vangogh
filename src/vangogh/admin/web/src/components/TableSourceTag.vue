<template>
  <el-tag v-if="sourceCode" type="warning" size="small">{{ sourceCode }}</el-tag>
  <el-tag v-else type="info" size="small">DuckDB</el-tag>
</template>

<script setup lang="ts">
// tables_meta.source_code 的展示口径唯一收口：非空 = 远程数据源 code（黄），
// 空 = 本地业务 DuckDB。加第三类来源/改文案只改这里。
defineProps<{ sourceCode: string | null | undefined }>()
</script>
