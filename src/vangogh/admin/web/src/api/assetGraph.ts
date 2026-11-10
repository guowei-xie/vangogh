import client from './client'

export type NodeKind =
  | 'user'
  | 'role_pack'
  | 'metric'
  | 'method'
  | 'sql_template'
  | 'system_prompt'
  | 'workflow'
  | 'table'
  | 'data_source'
  | 'data_app'

export type EdgeType =
  | 'grants'
  | 'includes'
  | 'stored_in'
  | 'app_uses'
  | 'depends_on'
  | 'mentions'
  | 'uses'

export type IssueCode =
  | 'orphan'
  | 'stale'
  | 'archived_in_use'
  | 'missing_asset'
  | 'missing_source'
  | 'idle_role'
  | 'dangling_mention'
  | 'dangling_ref'
  | 'sensitive_unrestricted'

export type Severity = 'error' | 'warn' | 'info'

export interface GraphNode {
  id: string
  kind: NodeKind
  /** 业务键：code / 表名 / token id */
  key: string
  label: string
  /** active / archived / deleted / missing / disabled / draft ... */
  status: string
  db_id?: number
  description?: string | null
  updated_at?: string | null
  last_used_at?: string | null
  current_version?: string | null
  sensitivity?: string
  schema?: string | null
  column_count?: number
  source_code?: string | null
  global?: boolean
  local?: boolean
  /** 绑定运营视角下：该共享资产还被几个别的角色包引用 */
  other_role_count?: number
  metrics: {
    calls?: number
    ref_count?: number
    grant_count?: number
    active_users?: number
  }
  issues: IssueCode[]
}

export interface AclSummary {
  denied_columns: string[]
  row_filter: boolean
  /** manifest 列了这张表，但网关授权表里没有对应行：实际查不了 */
  ungranted?: boolean
}

export interface GraphEdge {
  id: string
  type: EdgeType
  source: string
  target: string
  calls?: number
  granted?: boolean
  idle?: boolean
  pinned_version?: string | null
  versions?: string[]
  basis?: ('released' | 'pinned' | 'draft')[]
  draft_only?: boolean
  stale?: string
  acl?: AclSummary
}

export interface GraphIssue {
  code: IssueCode
  node_id: string
  severity: Severity
  message: string
  refs?: string[]
  /** stale 的原因码，前端用 staleLabel 渲染 */
  reason?: string
  versions?: string[]
}

export interface AssetGraph {
  nodes: GraphNode[]
  edges: GraphEdge[]
  issues: GraphIssue[]
  meta: {
    include_draft: boolean
    scoped: boolean
    window_days: number
    window_start: string
    window_end: string
  }
}

export const WINDOW_DAYS = [7, 30, 90] as const
export type WindowDays = (typeof WINDOW_DAYS)[number]

export const assetGraphApi = {
  get: (params: { window_days: WindowDays; include_draft: boolean }) =>
    client.get<AssetGraph>('/asset-graph', { params }).then((r) => r.data),
}
