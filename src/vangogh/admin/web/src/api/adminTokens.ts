import client from './client'
import type { TokenInstallChannel } from './tokens'

// 个人访问令牌（PAT）是后台用户的子资源：/admin-users/{userId}/tokens
export interface CreatePatReq {
  label?: string | null
  expires_in_days?: number | null
}

export interface CreatePatResp {
  token: string
  id: number
  admin_user_id: number
  username: string
  label: string | null
  expires_at: string | null
  install_channels: TokenInstallChannel[]
}

export interface PatListItem {
  id: number
  admin_user_id: number
  username: string
  label: string | null
  status: string
  expires_at: string | null
  last_used_at: string | null
  created_at: string
  created_by: string | null
}

export const adminTokensApi = {
  list: (userId: number, opts?: { archived?: boolean }) =>
    client
      .get<PatListItem[]>(`/admin-users/${userId}/tokens`, {
        params: opts?.archived ? { archived: true } : undefined,
      })
      .then((r) => r.data),
  create: (userId: number, req: CreatePatReq) =>
    client.post<CreatePatResp>(`/admin-users/${userId}/tokens`, req).then((r) => r.data),
  revoke: (userId: number, tokenId: number) =>
    client.post(`/admin-users/${userId}/tokens/${tokenId}/revoke`).then((r) => r.data),
  updateExpires: (userId: number, tokenId: number, expires_at: string | null) =>
    client
      .patch(`/admin-users/${userId}/tokens/${tokenId}/expires`, { expires_at })
      .then((r) => r.data),
}
