<template>
  <template v-if="refs?.length">
    <el-tooltip
      v-for="ref in refs"
      :key="`${ref.role_pack_code}@${ref.version}`"
      :content="activeRefTip(ref)"
      placement="top"
    >
      <el-tag
        :type="activeRefTagType(ref)"
        size="small"
        effect="plain"
        style="margin: 2px"
      >
        {{ ref.role_pack_code }} · {{ ref.version }}
      </el-tag>
    </el-tooltip>
  </template>
  <span v-else style="color: var(--ht-text-muted)">—</span>
</template>

<script setup lang="ts">
import type { ActiveRefItem } from '../api/content'

defineProps<{ refs?: ActiveRefItem[] }>()

function activeRefTagType(ref: ActiveRefItem): 'success' | 'warning' | 'primary' {
  if (ref.released && ref.pinned) return 'primary'
  if (ref.released) return 'success'
  return 'warning'
}

function activeRefTip(ref: ActiveRefItem): string {
  const tags: string[] = []
  if (ref.released) tags.push('发布中')
  if (ref.pinned) tags.push('Pin')
  return `${ref.role_pack_name}（${ref.role_pack_code}） v${ref.version} · ${tags.join(' / ')}`
}
</script>
