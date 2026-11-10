import client from './client'

// 远程数据源：config.ini [data_source.*] 是唯一真源，后台只读展示 + 健康检查 +
// 表元数据同步，没有 CRUD。api_key 永远不会出现在任何响应里。

export interface DataSourceItem {
  code: string
  base_url: string
  enabled: boolean
  api_key_configured: boolean
  timeout_sec: number
  max_response_mb: number
  synced_tables: number
}

export interface DataSourceHealth {
  code: string
  // 远端 /me 原样透传：app_code / name / tables / rate_limit / query_limits 等
  me: Record<string, unknown>
}

export type DiffStatus = 'new' | 'synced' | 'drifted' | 'conflict' | 'not_ready' | 'archived'

export interface DiffTableEntry {
  name: string
  description: string
  row_count: number | null
  status: DiffStatus
  conflict_with?: string
  columns_added: string[]
  columns_removed: string[]
}

export interface DataSourceDiff {
  code: string
  tables: DiffTableEntry[]
  // 本地登记为本源且在用、远端已不可查的表（远端下架/改名信号，供人工下线；已下线的不再列入）
  local_only: string[]
}

export interface SyncResult {
  code: string
  upserted: { name: string; columns_added: string[]; columns_removed: string[] }[]
  conflicts: { name: string; conflict_with: string }[]
  not_found: string[]
  // 远端已列出但底表尚未建成（如远端新开放的表要等下一次整跑），本次跳过
  not_ready: string[]
  // 本地已下线的表：同步不复活，要用先去表元数据归档页恢复
  skipped_archived: string[]
}

export const dataSourcesApi = {
  // 停用的数据源（config.ini 里 enabled=false 的段）前端一律不展示，在这一处统一滤掉
  list: () =>
    client
      .get<{ sources: DataSourceItem[] }>('/_introspect/sources')
      .then((r) => r.data.sources.filter((s) => s.enabled)),
  health: (code: string) =>
    client
      .get<DataSourceHealth>(`/_introspect/sources/${encodeURIComponent(code)}/health`)
      .then((r) => r.data),
  diffTables: (code: string) =>
    client
      .get<DataSourceDiff>(`/_introspect/sources/${encodeURIComponent(code)}/tables`)
      .then((r) => r.data),
  syncTables: (code: string, tables?: string[]) =>
    client
      .post<SyncResult>(`/_introspect/sources/${encodeURIComponent(code)}/sync-tables`, {
        tables: tables ?? null,
      })
      .then((r) => r.data),
}
