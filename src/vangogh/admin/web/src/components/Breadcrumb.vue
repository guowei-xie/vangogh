<template>
  <!-- 只有一级时面包屑与页面标题重复，自我隐藏 -->
  <el-breadcrumb v-if="segments.length > 1" separator="/" class="bc">
    <el-breadcrumb-item v-for="(seg, i) in segments" :key="i">
      <span :class="{ 'bc-current': i === segments.length - 1 }">{{ seg }}</span>
    </el-breadcrumb-item>
  </el-breadcrumb>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'

const route = useRoute()

const segments = computed<string[]>(() => {
  const raw = route.meta?.breadcrumb
  if (Array.isArray(raw) && raw.length > 0) return raw as string[]
  // 兜底：用最后一级路径名
  const last = route.path.split('/').filter(Boolean).pop()
  return last ? [last] : ['vangogh']
})
</script>

<style scoped>
.bc {
  font-size: 13px;
}
.bc-current {
  color: var(--ht-text-strong);
  font-weight: 500;
}
</style>
