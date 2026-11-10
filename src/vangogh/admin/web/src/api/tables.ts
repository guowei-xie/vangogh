import client from './client'
import type { ActiveRefItem, ReferenceItem } from './content'

export interface TableListItem {
  name: string
  schema: string
  sensitivity: string | null
  description: string | null
  last_synced_at: string | null
  source_code: string | null
  /** false = 已下线（只在归档列表里出现） */
  enabled: boolean
  /** 所属远程数据源是否启用；false 的表前端一律不展示 */
  source_enabled: boolean
  column_count: number
  active_refs: ActiveRefItem[]
}

export interface ColumnMeta {
  name: string
  type?: string
  cn_name?: string
  semantic?: string
  [k: string]: unknown
}

export interface TableDetail {
  name: string
  schema: string
  sensitivity: string | null
  description: string | null
  columns: ColumnMeta[] | null
  last_synced_at: string | null
  source_code: string | null
  enabled: boolean
  references: ReferenceItem[]
}

export interface TableMetaUpdateReq {
  description?: string
  sensitivity?: 'public' | 'internal' | 'sensitive'
  columns_json?: ColumnMeta[]
}

export const tablesApi = {
  // 默认只取在用表（已下线的由后端滤掉）；停用数据源下的表在这一处统一滤掉。
  // 表元数据页、授权下拉、工作台计数都走这里，因此都不展示两者。
  // 归档列表不滤数据源：归档页是唯一的恢复入口，数据源停用了也得能找到。
  list: (opts: { archived?: boolean } = {}) =>
    opts.archived
      ? client.get<TableListItem[]>('/tables', { params: { archived: true } }).then((r) => r.data)
      : client
          .get<TableListItem[]>('/tables')
          .then((r) => r.data.filter((t) => t.source_enabled)),
  get: (name: string) =>
    client.get<TableDetail>(`/tables/${encodeURIComponent(name)}`).then((r) => r.data),
  patch: (name: string, req: TableMetaUpdateReq) =>
    client.patch(`/tables/${encodeURIComponent(name)}`, req).then((r) => r.data),
  /** 下线；仍被引用时 409 TABLE_IN_USE（details 带 role_packs / data_apps），调用方自行展示 */
  disable: (name: string) =>
    client
      .post(`/tables/${encodeURIComponent(name)}/disable`, null, { skipErrorToast: true })
      .then((r) => r.data),
  enable: (name: string) =>
    client.post(`/tables/${encodeURIComponent(name)}/enable`).then((r) => r.data),
}
