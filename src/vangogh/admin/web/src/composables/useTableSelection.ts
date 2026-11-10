import { ref, type Ref } from 'vue'
import type { TableInstance } from 'element-plus'

/**
 * el-table 多选状态。勾选态存在表格组件内部，清空必须走 tableRef.clearSelection()，
 * 只清 selected 会留下勾，下次再勾就混进旧行。模板上绑 ref="tableRef" 与 @selection-change。
 */
export function useTableSelection<T>() {
  const tableRef = ref<TableInstance>()
  const selected = ref([]) as Ref<T[]>
  function onSelectionChange(rows: T[]) {
    selected.value = rows
  }
  function clearSelection() {
    tableRef.value?.clearSelection()
    selected.value = []
  }
  return { tableRef, selected, onSelectionChange, clearSelection }
}
