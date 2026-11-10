import client from './client'

export interface UserPreferenceSummary {
  token_id: number
  user_label: string | null
  version: number
  content_hash: string
  content_bytes: number
  source_client: string
  sync_enabled: boolean
  updated_at: string
}

export interface UserPreferenceDetail extends UserPreferenceSummary {
  content: string
  created_at: string
}

export interface UserPreferenceRevisionItem {
  id: number
  version: number
  content_hash: string
  content_bytes: number
  source_client: string
  created_at: string
}

export interface UserPreferenceRevisionDetail extends UserPreferenceRevisionItem {
  token_id: number
  content: string
}

export interface UserPreferenceDiff {
  from_version: number
  to_version: number
  from_label: string
  to_label: string
  unified_diff: string
}

export const userPreferencesApi = {
  list: (opts?: { q?: string; sync_enabled?: boolean; limit?: number }) => {
    const params: Record<string, unknown> = {}
    if (opts?.q) params.q = opts.q
    if (opts?.sync_enabled !== undefined) params.sync_enabled = opts.sync_enabled
    if (opts?.limit) params.limit = opts.limit
    return client
      .get<UserPreferenceSummary[]>('/user-preferences', { params })
      .then((r) => r.data)
  },
  get: (tokenId: number) =>
    client
      .get<UserPreferenceDetail>(`/user-preferences/${tokenId}`)
      .then((r) => r.data),
  listRevisions: (tokenId: number) =>
    client
      .get<UserPreferenceRevisionItem[]>(`/user-preferences/${tokenId}/revisions`)
      .then((r) => r.data),
  getRevision: (tokenId: number, revisionId: number) =>
    client
      .get<UserPreferenceRevisionDetail>(
        `/user-preferences/${tokenId}/revisions/${revisionId}`,
      )
      .then((r) => r.data),
  diff: (tokenId: number, fromVersion: number, toVersion: number) =>
    client
      .get<UserPreferenceDiff>(`/user-preferences/${tokenId}/diff`, {
        params: { from: fromVersion, to: toVersion },
      })
      .then((r) => r.data),
}
