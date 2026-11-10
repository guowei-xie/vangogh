<template>
  <el-tooltip
    :content="meta.tip ?? ''"
    placement="top"
    :show-after="300"
    :disabled="!meta.tip"
  >
    <span v-if="variant === 'soft' || variant === 'dot'" :class="pillClass">
      <span v-if="variant === 'dot'" class="ht-status-pill__dot" />
      {{ meta.text }}
    </span>
    <el-tag v-else :type="meta.type" size="small" disable-transitions>
      {{ meta.text }}
    </el-tag>
  </el-tooltip>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { statusMeta, type StatusKind } from '../utils/enums'

/**
 * variant：
 * - 'soft'（默认）：浅底深字胶囊，最克制，适合密集表格
 * - 'dot'：胶囊 + 左侧色点，强调"待处理"等需要扫视的状态
 * - 'solid'：保留旧的 el-tag 实色，兼容场景
 */
type Variant = 'soft' | 'dot' | 'solid'

const props = withDefaults(
  defineProps<{
    status: string | null | undefined
    kind: StatusKind
    variant?: Variant
  }>(),
  { variant: 'soft' },
)

const meta = computed(() => statusMeta(props.kind, props.status))
const pillClass = computed(() => `ht-status-pill ht-status-pill--${meta.value.tone}`)
</script>
