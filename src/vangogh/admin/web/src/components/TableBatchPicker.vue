<template>
  <el-dialog
    :model-value="modelValue"
    title="批量添加表"
    width="860px"
    append-to-body
    destroy-on-close
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
    @open="onOpen"
  >
    <el-input
      v-model="keyword"
      clearable
      placeholder="按表名 / schema / 数据源 / 描述筛选"
      style="margin-bottom: 8px"
    />
    <el-table
      ref="tableRef"
      :data="filteredRows"
      row-key="name"
      height="420"
      size="small"
      @selection-change="onSelectionChange"
    >
      <el-table-column type="selection" width="40" :selectable="(row: TableListItem) => !isTaken(row)" reserve-selection />
      <el-table-column label="表名" min-width="220">
        <template #default="{ row }">
          {{ row.name }}
          <el-tag v-if="isTaken(row)" size="small" type="info">已配置</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="schema" label="schema" width="120" />
      <el-table-column label="数据源" width="110">
        <template #default="{ row }"><TableSourceTag :source-code="row.source_code" /></template>
      </el-table-column>
      <el-table-column prop="description" label="描述" min-width="200" show-overflow-tooltip />
      <el-table-column prop="column_count" label="列数" width="60" />
    </el-table>
    <template #footer>
      <span class="picker-hint">已选 {{ selected.length }} 张；默认全部列可查，添加后需保存才生效</span>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" :disabled="!selected.length" @click="confirm">添加</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { toRef } from 'vue'
import type { TableListItem } from '../api/tables'
import { useListView } from '../composables/useListView'
import { useTableSelection } from '../composables/useTableSelection'
import TableSourceTag from './TableSourceTag.vue'

/** 表 ACL 批量勾选弹窗。候选由父组件传入（停用数据源下的表已在 api 层滤掉），
 * 已配置的表不可勾选——一张表只能配一条 ACL。 */
const props = defineProps<{
  modelValue: boolean
  options: TableListItem[]
  /** 表名 → 已占用它的条目下标；有值即已配置 */
  takenFirst: Record<string, number>
}>()
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'confirm', names: string[]): void
}>()

const { keyword, filteredRows, reset } = useListView(toRef(props, 'options'), {
  searchAccessor: (t) => `${t.name} ${t.schema} ${t.source_code ?? 'DuckDB'} ${t.description ?? ''}`,
})
const { tableRef, selected, onSelectionChange, clearSelection } = useTableSelection<TableListItem>()

function isTaken(row: TableListItem): boolean {
  return props.takenFirst[row.name] !== undefined
}

function onOpen() {
  reset()
  clearSelection()
}

function confirm() {
  emit('confirm', selected.value.map((t) => t.name))
  emit('update:modelValue', false)
}
</script>

<style scoped>
.picker-hint {
  color: #909399;
  font-size: 12px;
  margin-right: 12px;
}
</style>
