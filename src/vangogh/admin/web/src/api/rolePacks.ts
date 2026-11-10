import client from './client'
import type { AssetWarning } from './content'

/** compose / 覆盖保存的返回：warnings 为包内一致性弱告警（工作流依赖的方法 / 指标未入包） */
export interface ComposeResult {
  role_pack_id: number
  version: string
  checksum: string
  warnings: AssetWarning[]
}

export interface StaleRefItem {
  kind: string
  code: string
  reason: string
}

interface RolePackBase {
  id: number
  code: string
  name: string
  description: string | null
  current_version: string | null
  status: string
}

export interface RolePackListItem extends RolePackBase {
  // 仅指"当前发布中"版本的过时引用；归档列表里为空数组。
  current_version_stale_refs: StaleRefItem[]
  current_version_stale_ref_count: number
}

export interface RolePackVersion {
  version: string
  status: string
  checksum: string | null
  change_summary: string | null
  released_at: string | null
  ever_released_at: string | null
  pinned_count: number
  stale_refs: StaleRefItem[]
  stale_ref_count: number
}

export interface BoundTokenItem {
  token_id: number
  user_label: string
  status: string
  pinned_version: string | null
}

// 角色包 ↔ 后台运营 1:1 绑定（bound=false 时其余字段缺省）。
export interface RolePackOperatorInfo {
  bound: boolean
  admin_user_id?: number
  username?: string
  display_name?: string
  user_status?: 'active' | 'disabled'
  granted_by?: string | null
  granted_at?: string | null
}

export interface RolePackDetail extends RolePackBase {
  versions: RolePackVersion[]
}

export interface TableAclEntry {
  table_name: string
  allowed_columns: string[]
  row_filter_sql?: string | null
}

export interface ComposeVersionReq {
  version: string
  system_prompt_code: string
  sql_template_codes?: string[]
  workflow_codes?: string[]
  metric_codes?: string[]
  method_codes?: string[]
  table_acl?: TableAclEntry[]
  change_summary?: string | null
}

export interface SqlTemplateItem {
  id: string
  name: string
  sql: string
  params: unknown[]
}

export interface WorkflowItem {
  id: string
  name: string
  workflow_md: string
  contract: Record<string, unknown>
}

export interface MethodItem {
  id: string
  name: string
  script: string | null
  params_schema: Record<string, unknown>[]
  recommended_deps: string
}

export interface ManifestJson {
  role: string
  name: string
  description: string
  version: string
  system_prompt: string
  system_prompt_code: string
  references: {
    tables_md: string
    metrics_md: string
    methods_md: string
  }
  sql_templates: SqlTemplateItem[]
  // 仅含 script_example 非空的方法；纯 prose 方法只在 references.methods_md 出现。
  methods?: MethodItem[]
  workflows: WorkflowItem[]
  metric_codes?: string[]
  method_codes?: string[]
  workflow_codes?: string[]
  table_acl?: TableAclEntry[]
  checksum?: string
}

export const rolePacksApi = {
  list: (opts?: { archived?: boolean }) =>
    client
      .get<RolePackListItem[]>('/role-packs', {
        params: opts?.archived ? { archived: true } : undefined,
      })
      .then((r) => r.data),
  create: (req: { code: string; name: string; description?: string }) =>
    client.post<{ id: number; code: string }>('/role-packs', req).then((r) => r.data),
  get: (code: string) =>
    client.get<RolePackDetail>(`/role-packs/${encodeURIComponent(code)}`).then((r) => r.data),
  composeVersion: (code: string, req: ComposeVersionReq) =>
    client
      .post<ComposeResult>(`/role-packs/${encodeURIComponent(code)}/versions`, req)
      .then((r) => r.data),
  updateDraftVersion: (code: string, version: string, req: ComposeVersionReq) =>
    client
      .put<ComposeResult>(
        `/role-packs/${encodeURIComponent(code)}/versions/${encodeURIComponent(version)}`,
        req,
      )
      .then((r) => r.data),
  release: (code: string, version: string) =>
    client
      .post<{ ok: boolean; previous_released_version: string | null }>(
        `/role-packs/${encodeURIComponent(code)}/versions/${encodeURIComponent(version)}/release`,
      )
      .then((r) => r.data),
  unrelease: (code: string, version: string) =>
    client
      .post<{ ok: boolean; code: string; version: string; status: string }>(
        `/role-packs/${encodeURIComponent(code)}/versions/${encodeURIComponent(version)}/unrelease`,
      )
      .then((r) => r.data),
  replaceAssignment: (code: string, version: string, token_ids: number[]) =>
    client
      .put<{ ok: boolean; pinned: number; unpinned: number; unchanged: number }>(
        `/role-packs/${encodeURIComponent(code)}/versions/${encodeURIComponent(version)}/assignment`,
        { token_ids },
      )
      .then((r) => r.data),
  listBoundTokens: (code: string) =>
    client
      .get<BoundTokenItem[]>(`/role-packs/${encodeURIComponent(code)}/bound-tokens`)
      .then((r) => r.data),
  getOperator: (code: string) =>
    client
      .get<RolePackOperatorInfo>(`/role-packs/${encodeURIComponent(code)}/operator`)
      .then((r) => r.data),
  bindOperator: (code: string, adminUserId: number) =>
    client
      .put<{ ok: boolean; role_pack_id: number; admin_user_id: number; previous_admin_user_id: number | null }>(
        `/role-packs/${encodeURIComponent(code)}/operator`,
        { admin_user_id: adminUserId },
      )
      .then((r) => r.data),
  unbindOperator: (code: string) =>
    client
      .delete<{ ok: boolean; removed: boolean }>(
        `/role-packs/${encodeURIComponent(code)}/operator`,
      )
      .then((r) => r.data),
  getManifest: (code: string, version: string) =>
    client
      .get<ManifestJson>(
        `/role-packs/${encodeURIComponent(code)}/versions/${encodeURIComponent(version)}/manifest`,
      )
      .then((r) => r.data),
  delete: (code: string) =>
    client
      .delete<{ ok: boolean; code: string; status: string }>(
        `/role-packs/${encodeURIComponent(code)}`,
        { data: { confirmation_code: code } },
      )
      .then((r) => r.data),
  restore: (code: string) =>
    client
      .post<{ ok: boolean; code: string; status: string }>(
        `/role-packs/${encodeURIComponent(code)}/restore`,
      )
      .then((r) => r.data),
}
