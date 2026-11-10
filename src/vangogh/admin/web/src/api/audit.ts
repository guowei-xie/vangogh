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

export interface AuditQuery {
  token_hash?: string
  role_pack_code?: string
  table?: string
  from?: string
  to?: string
  limit?: number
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
    client
      .get<AuditLogItem[]>('/audit', { params: q })
      .then((r) => r.data),

  /** 运营动作概览。它从分析看板搬来这里——运营自己做了什么是审计，不是用量。 */
  summary: (q: OpsSummaryQuery) =>
    client.get<OpsSummaryResp>('/audit/summary', { params: q }).then((r) => r.data),
}
