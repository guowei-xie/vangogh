import client from './client'
import type { ProposalTargetKind } from './changeProposals'

export type FeedbackMaterialStatus = 'available' | 'consumed' | 'archived'

export interface FeedbackMaterialListItem {
  id: number
  source_feedback_id: number
  batch_id: string | null
  role_pack_id: number | null
  role_pack_code: string | null
  role_pack_name: string | null
  status: FeedbackMaterialStatus
  candidate_count: number
  target_kinds: string[]
  /** 经审批人修正正文的候选数（老后台无此字段） */
  reviewer_revised_count?: number
  /** 是否带审批人补充说明 */
  has_reviewer_note?: boolean
  session_scenario: string | null
  expected_outcome: string | null
  consume_count: number
  last_consumed_at: string | null
  last_proposal_id: number | null
  archived_by: string | null
  archived_by_display: string | null
  archived_reason: string | null
  archived_at: string | null
  created_at: string
  updated_at: string
}

export interface FeedbackMaterialProposal {
  id: number
  target_kind: ProposalTargetKind
  target_code: string
  kind: 'new' | 'update'
  summary: string | null
  status: string
  created_by: string | null
  created_by_display: string | null
  created_at: string
}

export interface FeedbackMaterialDetail extends FeedbackMaterialListItem {
  candidates: Record<string, unknown>[] | null
  proposals: FeedbackMaterialProposal[]
}

export const feedbackMaterialApi = {
  list: (params?: { status?: FeedbackMaterialStatus; target_kind?: ProposalTargetKind; limit?: number }) =>
    client
      .get<FeedbackMaterialListItem[]>('/feedback-materials', { params })
      .then((r) => r.data),
  get: (id: number) =>
    client.get<FeedbackMaterialDetail>(`/feedback-materials/${id}`).then((r) => r.data),
  // reviewer 由后端从已登录身份注入，前端不再传。
  archive: (id: number, reason?: string) =>
    client
      .post(`/feedback-materials/${id}/archive`, { reason })
      .then((r) => r.data),
  restore: (id: number) =>
    client.post(`/feedback-materials/${id}/restore`).then((r) => r.data),
}
