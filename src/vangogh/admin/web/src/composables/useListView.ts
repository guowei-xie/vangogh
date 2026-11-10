import { computed, ref, watch, type Ref, type ComputedRef } from 'vue'

/**
 * 通用列表视图：把全量 rows → 搜索 → 排序 → 输出 displayRows，
 * 再喂给 useClientPagination 切片。
 *
 * - searchAccessor 返回该行可被关键字命中的拼接串（小写化由本 composable 完成）
 * - 排序通过 sortBy / sortOrder 双 ref 控制，sortBy 为 null 时保持原序
 * - 关键字与排序变更时通过 onReset 回调通知调用方回到第一页
 */
export interface UseListViewOptions<T> {
  searchAccessor?: (row: T) => string
  defaultSort?: { by: string; order: 'asc' | 'desc' } | null
  /** 当 keyword 或 sort 变化时调用（一般用于把分页重置到第一页） */
  onReset?: () => void
}

export interface UseListViewReturn<T> {
  keyword: Ref<string>
  sortBy: Ref<string | null>
  sortOrder: Ref<'asc' | 'desc'>
  filteredRows: ComputedRef<T[]>
  displayRows: ComputedRef<T[]>
  /** 当前是否处于"过滤后"状态（用于显示清除按钮） */
  isFiltering: ComputedRef<boolean>
  reset: () => void
  /** Element Table 的 sort-change 直接转接进来 */
  onSortChange: (e: { prop: string | null; order: 'ascending' | 'descending' | null }) => void
}

export function useListView<T>(
  rows: Ref<T[]>,
  opts: UseListViewOptions<T> = {},
): UseListViewReturn<T> {
  const keyword = ref('')
  const sortBy = ref<string | null>(opts.defaultSort?.by ?? null)
  const sortOrder = ref<'asc' | 'desc'>(opts.defaultSort?.order ?? 'desc')

  const filteredRows = computed<T[]>(() => {
    const kw = keyword.value.trim().toLowerCase()
    if (!kw || !opts.searchAccessor) return rows.value
    const accessor = opts.searchAccessor
    return rows.value.filter((row) => accessor(row).toLowerCase().includes(kw))
  })

  const displayRows = computed<T[]>(() => {
    const list = filteredRows.value
    const by = sortBy.value
    if (!by) return list
    const order = sortOrder.value
    const copy = [...list]
    copy.sort((a, b) => {
      const av = (a as Record<string, unknown>)[by]
      const bv = (b as Record<string, unknown>)[by]
      return compare(av, bv) * (order === 'asc' ? 1 : -1)
    })
    return copy
  })

  const isFiltering = computed(() => keyword.value.trim().length > 0)

  function reset() {
    keyword.value = ''
    sortBy.value = opts.defaultSort?.by ?? null
    sortOrder.value = opts.defaultSort?.order ?? 'desc'
  }

  function onSortChange(e: {
    prop: string | null
    order: 'ascending' | 'descending' | null
  }) {
    if (!e.prop || !e.order) {
      sortBy.value = null
    } else {
      sortBy.value = e.prop
      sortOrder.value = e.order === 'ascending' ? 'asc' : 'desc'
    }
  }

  if (opts.onReset) {
    watch([keyword, sortBy, sortOrder], () => opts.onReset?.())
  }

  return {
    keyword,
    sortBy,
    sortOrder,
    filteredRows,
    displayRows,
    isFiltering,
    reset,
    onSortChange,
  }
}

function compare(a: unknown, b: unknown): number {
  if (a == null && b == null) return 0
  if (a == null) return -1
  if (b == null) return 1
  if (typeof a === 'number' && typeof b === 'number') return a - b
  if (typeof a === 'boolean' && typeof b === 'boolean') {
    return (a === b ? 0 : a ? 1 : -1)
  }
  // 默认按字符串比较；时间戳字符串的字典序与时间序一致（ISO8601）
  return String(a).localeCompare(String(b))
}

/**
 * 列显隐偏好：按 storageKey 持久化到 localStorage。
 * - allColumns: 所有可选列定义 { key, label, default }
 * - 返回 visible 集合，调用方通过 isVisible(key) 控制 el-table-column 的 v-if
 */
export interface ColumnOption {
  key: string
  label: string
  default: boolean
  /** 是否锁定（不可被取消，例如操作列） */
  locked?: boolean
}

export function useColumnVisibility(storageKey: string, allColumns: ColumnOption[]) {
  const defaults = allColumns.filter((c) => c.default || c.locked).map((c) => c.key)
  const visible = ref<Set<string>>(loadVisible(storageKey, defaults))

  function isVisible(key: string): boolean {
    return visible.value.has(key)
  }

  function toggle(key: string, on: boolean) {
    const col = allColumns.find((c) => c.key === key)
    if (col?.locked) return
    const next = new Set(visible.value)
    if (on) next.add(key)
    else next.delete(key)
    visible.value = next
    saveVisible(storageKey, next)
  }

  function reset() {
    visible.value = new Set(defaults)
    saveVisible(storageKey, visible.value)
  }

  return { visible, isVisible, toggle, reset, columns: allColumns }
}

function loadVisible(key: string, defaults: string[]): Set<string> {
  try {
    const raw = localStorage.getItem(key)
    if (!raw) return new Set(defaults)
    const arr = JSON.parse(raw) as string[]
    return new Set(arr)
  } catch {
    return new Set(defaults)
  }
}

function saveVisible(key: string, set: Set<string>) {
  try {
    localStorage.setItem(key, JSON.stringify([...set]))
  } catch {
    /* noop */
  }
}

/**
 * 导出 CSV：传入显示行 + 列定义，自动处理引号转义。
 * 仅在浏览器环境调用。
 */
export interface CsvColumn<T> {
  header: string
  value: (row: T) => string | number | boolean | null | undefined
}

export function exportCsv<T>(filename: string, rows: T[], columns: CsvColumn<T>[]) {
  const head = columns.map((c) => csvCell(c.header)).join(',')
  const body = rows
    .map((row) => columns.map((c) => csvCell(c.value(row))).join(','))
    .join('\n')
  const csv = `﻿${head}\n${body}` // BOM，Excel 识别 UTF-8
  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}

function csvCell(v: unknown): string {
  if (v === null || v === undefined) return ''
  const s = String(v)
  if (/[",\n]/.test(s)) return `"${s.replace(/"/g, '""')}"`
  return s
}
