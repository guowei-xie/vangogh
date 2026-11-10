import client from './client'

export interface FeedbackListItem {
  id: number
  batch_id: string
  user_label: string | null
  status: string
  role_pack_id: number | null
  role_pack_code: string | null
  role_pack_name: string | null
  created_at: string
  candidate_count: number
  /** 已处理反馈的采纳条数；待处理为 null */
  accepted_candidate_count: number | null
  has_context: boolean
}

/** 逐条决策明细（resolve 通道写入；整批处理的存量数据为 null） */
export interface CandidateDecision {
  index: number
  candidate_id: string | null
  decision: 'accept' | 'reject'
  actor: string
  reason: string | null
  decided_at: string
}

export interface FeedbackDetail extends Omit<FeedbackListItem, 'candidate_count' | 'has_context'> {
  session_scenario: string | null
  expected_outcome: string | null
  candidates: Record<string, unknown>[] | null
  candidate_decisions: CandidateDecision[] | null
}

export interface CandidateDecisionReq {
  candidate_id?: string | null
  decision: 'accept' | 'reject'
  reason?: string | null
}

export interface ResolveFeedbackResp {
  ok: boolean
  status: string
  accepted_candidate_count: number
  candidate_count: number
  material_id: number | null
  material_status: string | null
  created: boolean
}

export interface RevertFeedbackResp {
  ok: boolean
  status: string
  archived_material_ids: number[]
}

/** 部分采纳判定：已处理且采纳数小于候选总数（List/Detail 共用同一口径） */
export function isPartialAccepted(
  status: string,
  accepted: number | null | undefined,
  total: number,
): boolean {
  return status === 'accepted' && accepted != null && accepted < total
}

export const feedbackApi = {
  list: (status?: string) =>
    client
      .get<FeedbackListItem[]>('/feedback', {
        params: status ? { status } : undefined,
      })
      .then((r) => r.data),
  get: (id: number) =>
    client.get<FeedbackDetail>(`/feedback/${id}`).then((r) => r.data),
  // 写路径统一走 resolve（全采纳/全忽略是 decisions 的特例）；
  // reviewer 由后端从已登录身份注入，前端不传。
  /** 逐条采纳/忽略：decisions 按候选数组顺序全覆盖 */
  resolve: (id: number, decisions: CandidateDecisionReq[], reason?: string) =>
    client
      .post<ResolveFeedbackResp>(`/feedback/${id}/resolve`, { decisions, reason })
      .then((r) => r.data),
  /** 退回重审：已处理反馈回到待处理，关联的可用素材自动归档 */
  revert: (id: number, reason?: string) =>
    client
      .post<RevertFeedbackResp>(`/feedback/${id}/revert`, { reason })
      .then((r) => r.data),
}
