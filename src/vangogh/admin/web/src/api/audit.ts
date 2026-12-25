import client from './client'

/** 与后端 common/audit_source.CallSource 对齐。data_app 曾经漏在这里，
 *  于是对外应用的行在界面上渲染成灰色的「-」。 */
export type SubmitterSource = 'client' | 'data_app' | 'admin' | 'unknown'

export interface AuditLogItem {
  id: number
  token_hash: string | null
  token_hash_prefix: string | null
  submitter_label: string
  submitter_source: SubmitterSource
  role_pack_id: number | null
  role_pack_code: string | null
  role_pack_name: string | null
  tool: string
  tables: string[] | null
  ok: boolean
  err_code: string | null
  latency_ms: number | null
  rows_returned: number | null
  details: Record<string, unknown> | null
  ts: string
}

/** 调用明细与汇总共用的筛选条件，与后端 routes/audit.AuditFilter 同名。 */
export interface AuditFilterQuery {
  token_hash?: string
  role_code?: string
  tool?: string
  table?: string
  ok?: boolean
  slow?: boolean
  source?: SubmitterSource
  from?: string
  to?: string
}

export interface AuditQuery extends AuditFilterQuery {
  limit?: number
  offset?: number
}

export interface AuditPage {
  items: AuditLogItem[]
  total: number
  /** 筛选里那个 token 对应的分析师名，供筛选标签显示 */
  token_label: string | null
}

export interface DigestBucket {
  key: string
  calls: number
}

export interface AuditDigest {
  calls: number
  ok_calls: number
  slow_calls: number
  users: number
  first_ts: string | null
  last_ts: string | null
  by_tool: DigestBucket[]
  by_role: DigestBucket[]
  by_err: DigestBucket[]
  by_template: DigestBucket[]
  by_table: DigestBucket[]
  /** true = 常用表只统计了最近一部分调用 */
  tables_sampled: boolean
}

export interface OpsSummaryResp {
  series: Array<{ bucket: string; actions: number; ok_actions: number }>
  summary: { actions: number; active_operators: number }
  by_tool: Array<{
    tool: string
    actions: number
    ok_rate: number | null
    avg_latency_ms: number | null
  }>
  by_actor: Array<{ actor: string; actor_display: string; actions: number }>
  window: { from: string; to: string }
  has_data: Record<string, boolean>
}

export interface OpsSummaryQuery {
  from?: string
  to?: string
  granularity?: 'day' | 'week'
  actor?: string
}

export const auditApi = {
  query: (q: AuditQuery) =>
    client.get<AuditPage>('/audit', { params: q }).then((r) => r.data),

  /** 明细顶部的汇总，筛选条件与 query 完全一致。 */
  digest: (q: AuditFilterQuery) =>
    client.get<AuditDigest>('/audit/digest', { params: q }).then((r) => r.data),

  /** 运营动作概览。它从分析看板搬来这里——运营自己做了什么是审计，不是用量。 */
  summary: (q: OpsSummaryQuery) =>
    client.get<OpsSummaryResp>('/audit/summary', { params: q }).then((r) => r.data),
}
