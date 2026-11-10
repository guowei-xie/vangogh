import { computed, ref, type Ref } from 'vue'

/**
 * 客户端分页：把已加载的列表行按 page / pageSize 切片。
 *
 * - 任何列表替换（赋值给传入的 ref）后请显式 `page.value = 1`，避免停留在不存在的页。
 * - 默认 20 条/页，sizes [20, 50, 100]；如需调整传 ``initialPageSize``。
 */
export function useClientPagination<T>(rows: Ref<T[]>, initialPageSize = 20) {
  const page = ref(1)
  const pageSize = ref(initialPageSize)

  const visibleRows = computed(() => {
    const start = (page.value - 1) * pageSize.value
    return rows.value.slice(start, start + pageSize.value)
  })

  function resetToFirstPage() {
    page.value = 1
  }

  return { page, pageSize, visibleRows, resetToFirstPage }
}
