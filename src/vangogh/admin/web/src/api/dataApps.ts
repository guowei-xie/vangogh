import client from './client'
import type { TableAclEntry } from './rolePacks'

export interface DataAppListItem {
  id: number
  code: string
  name: string
  status: string
  allow_free_sql: boolean
  active_key_count: number
  last_called_at: string | null
  created_at: string
}

export interface DataAppKey {
  id: number
  key_prefix: string
  name: string | null
  status: string
  expires_at: string | null
  last_used_at: string | null
  created_at: string
  revoked_at: string | null
}

export interface DataAppDetail {
  id: number
  code: string
  name: string
  description: string | null
  status: string
  allow_free_sql: boolean
  rate_per_second: number | null
  rate_per_minute: number | null
  created_by: string | null
  created_at: string
  updated_at: string
  keys: DataAppKey[]
  acl: TableAclEntry[]
  template_codes: string[]
}

export interface CreateDataAppReq {
  code: string
  name: string
  description?: string | null
  allow_free_sql?: boolean
  rate_per_second?: number | null
  rate_per_minute?: number | null
}

export interface DataAppPatchReq {
  name?: string
  description?: string | null
  status?: 'active' | 'disabled' | 'archived'
  allow_free_sql?: boolean
  rate_per_second?: number | null
  rate_per_minute?: number | null
  clear_rate_limit?: boolean
}

export interface CreateKeyResp {
  api_key: string
  key_id: number
  key_prefix: string
  expires_at: string | null
}

export interface DataAppAuditItem {
  id: number
  tool: string
  tables: string[] | null
  ok: boolean
  err_code: string | null
  latency_ms: number | null
  rows_returned: number | null
  details: Record<string, unknown> | null
  ts: string
}

export interface DryRunReq {
  mode: 'sql' | 'template'
  sql?: string
  template_code?: string
  params?: Record<string, unknown>
}

export interface DryRunResp {
  columns: string[]
  rows: unknown[][]
  row_count: number
  elapsed_ms: number
  auto_limit_applied: boolean
  auto_limit_truncated: boolean
  effective_limit: number | null
}

export const dataAppsApi = {
  list: (status?: string) =>
    client
      .get<DataAppListItem[]>('/data-apps', {
        params: status ? { status } : undefined,
      })
      .then((r) => r.data),
  get: (id: number) =>
    client.get<DataAppDetail>(`/data-apps/${id}`).then((r) => r.data),
  create: (req: CreateDataAppReq) =>
    client
      .post<{ ok: boolean; id: number; code: string }>('/data-apps', req)
      .then((r) => r.data),
  patch: (id: number, req: DataAppPatchReq) =>
    client.patch(`/data-apps/${id}`, req).then((r) => r.data),
  replaceAcl: (id: number, entries: TableAclEntry[]) =>
    client
      .put<{ ok: boolean; count: number }>(`/data-apps/${id}/acl`, { entries })
      .then((r) => r.data),
  replaceTemplates: (id: number, codes: string[]) =>
    client
      .put<{ ok: boolean; count: number }>(`/data-apps/${id}/templates`, {
        template_codes: codes,
      })
      .then((r) => r.data),
  issueKey: (id: number, req: { name?: string; expires_in_days?: number | null }) =>
    client.post<CreateKeyResp>(`/data-apps/${id}/keys`, req).then((r) => r.data),
  revokeKey: (id: number, keyId: number) =>
    client
      .post<{ ok: boolean; key_prefix: string }>(
        `/data-apps/${id}/keys/${keyId}/revoke`,
      )
      .then((r) => r.data),
  audit: (
    id: number,
    opts?: { from?: string; to?: string; ok?: boolean; limit?: number },
  ) =>
    client
      .get<DataAppAuditItem[]>(`/data-apps/${id}/audit`, { params: opts })
      .then((r) => r.data),
  dryRun: (id: number, req: DryRunReq) =>
    client.post<DryRunResp>(`/data-apps/${id}/dry-run`, req).then((r) => r.data),
}
