<template>
  <div class="page-toolbar list-header">
    <div class="page-toolbar__title">
      <span class="page-toolbar__title-text">{{ title }}</span>
      <el-tag size="small" type="info" round>{{ totalLabel }}</el-tag>
      <el-tag
        v-if="filtersActive"
        size="small"
        type="warning"
        round
        closable
        @close="$emit('clear-filters')"
      >
        已筛选
      </el-tag>
    </div>
    <div class="page-toolbar__actions">
      <el-input
        v-if="searchable"
        :model-value="keyword"
        @update:model-value="$emit('update:keyword', $event)"
        :placeholder="searchPlaceholder"
        clearable
        :prefix-icon="Search"
        style="width: 240px"
      />
      <slot name="filters" />
      <el-button :icon="Refresh" @click="$emit('refresh')">刷新</el-button>
      <slot name="actions" />
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { Refresh, Search } from '@element-plus/icons-vue'

const props = withDefaults(
  defineProps<{
    title: string
    total: number
    filteredTotal?: number
    keyword?: string
    searchable?: boolean
    searchPlaceholder?: string
    filtersActive?: boolean
  }>(),
  {
    searchable: true,
    searchPlaceholder: '搜索关键字',
    filtersActive: false,
    keyword: '',
  },
)

defineEmits<{
  (e: 'update:keyword', v: string): void
  (e: 'refresh'): void
  (e: 'clear-filters'): void
}>()

const totalLabel = computed(() => {
  const total = props.total
  const shown = props.filteredTotal ?? total
  if (shown === total) return `共 ${total}`
  return `${shown} / ${total}`
})
</script>

<style scoped>
.list-header {
  margin-bottom: var(--ht-space-4);
}
</style>
