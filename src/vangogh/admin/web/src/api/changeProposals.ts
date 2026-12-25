import type { AxiosRequestConfig } from 'axios'
import client from './client'
import type { AssetWarning } from './content'

export type ProposalTargetKind =
  | 'metric'
  | 'method'
  | 'sql_template'
  | 'table_doc'
  | 'system_prompt'
  | 'workflow'
  | 'role_pack_version'
export type ProposalStatus = 'draft' | 'proposed' | 'merged' | 'rejected'
export type RevisionSource = 'candidate' | 'agent' | 'human'

export interface ProposalListItem {
  id: number
  source_feedback: number | null
  source_material_id: number | null
  target_kind: ProposalTargetKind
  target_code: string
  kind: 'new' | 'update'
  summary: string | null
  status: ProposalStatus
  created_by: string | null
  /** 展示用姓名：服务端解析 admin_users.display_name，解析不中回落原始 username */
  created_by_display: string | null
  reviewer: string | null
  reviewer_display: string | null
  merged_at: string | null
  created_at: string
  revision_count: number
  latest_revision: { source: RevisionSource; author: string | null; created_at: string } | null
  selected_revision_id: number | null
  /** 选中修订的来源；candidate 不可直接合并，列表批量合并据此跳过 */
  selected_revision_source: RevisionSource | null
}

export interface ProposalRevision {
  id: number
  source: RevisionSource
  author: string | null
  author_display: string | null
  payload: Record<string, unknown>
  rationale: string | null
  model_name: string | null
  created_at: string
}

export interface ProposalDetail
  extends Omit<ProposalListItem, 'revision_count' | 'latest_revision' | 'selected_revision_source'> {
  base_payload: Record<string, unknown> | null
  revisions: ProposalRevision[]
  // 该提案影响的角色包（按当前生效版本的引用计算）；globally_scoped=true 表示全局资产。
  affected_role_packs?: { id: number; code: string; name: string }[]
  globally_scoped?: boolean
}

export interface AddRevisionReq {
  source: 'human' | 'agent'
  // author 由后端从已登录身份注入，前端不再传。
  payload: Record<string, unknown>
  rationale?: string
  model_name?: string
}

export interface CreateProposalReq {
  target_kind: ProposalTargetKind
  target_code: string
  kind: 'new' | 'update'
  summary?: string
  base_payload?: Record<string, unknown> | null
}

export interface ApplyProposalResp {
  ok: boolean
  asset_id?: number | string
  content_hash?: string | null
  role_pack_id?: number
  version?: string
  checksum?: string | null
  /** 工作流 contract 坏引用 / compose 包内一致性告警（不拦截） */
  warnings?: AssetWarning[]
}

export const changeProposalApi = {
  list: (params?: { status?: string; target_kind?: ProposalTargetKind }) =>
    client.get<ProposalListItem[]>('/change-proposals', { params }).then((r) => r.data),
  create: (req: CreateProposalReq) =>
    client
      .post<{ id: number; status: ProposalStatus }>('/change-proposals', req)
      .then((r) => r.data),
  get: (id: number) =>
    client.get<ProposalDetail>(`/change-proposals/${id}`).then((r) => r.data),
  addRevision: (id: number, req: AddRevisionReq) =>
    client.post<{ revision_id: number; proposal_status: ProposalStatus; warnings: AssetWarning[] }>(
      `/change-proposals/${id}/revisions`,
      req,
    ).then((r) => r.data),
  select: (id: number, revision_id: number) =>
    client.post(`/change-proposals/${id}/select`, { revision_id }).then((r) => r.data),
  // reviewer 由后端从已登录身份注入，前端不再传。
  apply: (id: number, revision_id: number, config?: AxiosRequestConfig) =>
    client
      .post<ApplyProposalResp>(
        `/change-proposals/${id}/apply`,
        { revision_id },
        config,
      )
      .then((r) => r.data),
  reject: (id: number, config?: AxiosRequestConfig) =>
    client.post(`/change-proposals/${id}/reject`, {}, config).then((r) => r.data),
}
