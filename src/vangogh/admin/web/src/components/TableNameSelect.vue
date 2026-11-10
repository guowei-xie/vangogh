<template>
  <el-select
    :model-value="modelValue"
    filterable
    placeholder="选择表"
    style="width: 100%"
    @update:model-value="(v: string) => emit('update:modelValue', v)"
  >
    <el-option
      v-for="t in options"
      :key="t.name"
      :label="`${t.name}${t.schema ? ' [' + t.schema + ']' : ''}${
        takenByOther(t.name) ? ' — 已配置' : ''
      }`"
      :value="t.name"
      :disabled="takenByOther(t.name)"
    />
  </el-select>
</template>

<script setup lang="ts">
import type { TableListItem } from '../api/tables'

/** 表名下拉单拎成组件，不是为了复用，是为了性能：
 *
 * el-option 的条件一旦引用外层 `v-for` 的作用域变量（idx / entry），Vue 会把 el-select
 * 的默认插槽标成 DYNAMIC_SLOTS，而 `shouldUpdateComponent` 对该 patchFlag 无条件返回
 * true——于是在 row_filter_sql 里敲一个字符，每张卡片的全部表选项都要重建一遍 vnode
 * （表元数据是全量拉取的，量级 = 卡片数 × 表数）。挪进子组件后插槽只引用自己的 props，
 * 编译回 STABLE，props 没变就整棵跳过。
 */
const props = defineProps<{
  modelValue: string
  options: TableListItem[]
  /** 表名 → 最先占用它的条目下标；由父组件一次算好共享 */
  takenFirst: Record<string, number>
  idx: number
}>()
const emit = defineEmits<{ (e: 'update:modelValue', v: string): void }>()

// 当前条目自己选中的那张表不算"被占"，否则回显时自己的值会被置灰。
function takenByOther(name: string): boolean {
  const owner = props.takenFirst[name]
  return owner !== undefined && owner !== props.idx
}
</script>
