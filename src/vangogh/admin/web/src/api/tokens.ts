import client from './client'

export interface CreateTokenReq {
  user_label: string
  role_pack_codes?: string[]
  oa_ref?: string | null
  expires_in_days?: number | null
}

export interface TokenInstallChannel {
  channel: string
  label: string
  /** null = 未配 gateway_url 或该渠道安装说明尚未构建 */
  install_doc_url: string | null
}

export interface CreateTokenResp {
  token: string | null
  token_id: number
  user_label: string
  expires_at: string | null
  role_pack_codes: string[]
  new_token: boolean
  install_channels: TokenInstallChannel[]
}

export interface TokenListItem {
  id: number
  user_label: string
  status: string
  expires_at: string | null
  oa_ref: string | null
  created_at: string
  role_pack_codes: string[]
}

export interface TokenRolePackInfo {
  code: string
  name: string
  pinned_version: string | null
  current_version: string | null
  effective_version: string | null
}

export interface TokenDetail {
  id: number
  user_label: string
  status: string
  expires_at: string | null
  oa_ref: string | null
  created_at: string
  role_pack_codes: string[]
  role_packs: TokenRolePackInfo[]
}

export const tokensApi = {
  create: (req: CreateTokenReq) =>
    client.post<CreateTokenResp>('/tokens', req).then((r) => r.data),
  list: (opts?: { userLabel?: string; archived?: boolean }) => {
    const params: Record<string, unknown> = {}
    if (opts?.userLabel) params.user_label = opts.userLabel
    if (opts?.archived) params.archived = true
    return client
      .get<TokenListItem[]>('/tokens', {
        params: Object.keys(params).length ? params : undefined,
      })
      .then((r) => r.data)
  },
  get: (id: number) =>
    client.get<TokenDetail>(`/tokens/${id}`).then((r) => r.data),
  revoke: (id: number) =>
    client
      .post<{ ok: boolean; user_label: string }>(`/tokens/${id}/revoke`)
      .then((r) => r.data),
  replaceRoles: (id: number, codes: string[], oa_ref?: string) =>
    client
      .put<{ ok: boolean; added: number; removed: number; unchanged: number }>(
        `/tokens/${id}/roles`,
        { role_pack_codes: codes, oa_ref },
      )
      .then((r) => r.data),
  regenerate: (id: number) =>
    client
      .post<{
        token: string
        token_id: number
        user_label: string
        install_channels: TokenInstallChannel[]
      }>(`/tokens/${id}/regenerate`)
      .then((r) => r.data),
  updateExpires: (id: number, expiresAt: string | null) =>
    client
      .patch<{
        ok: boolean
        token_id: number
        user_label: string
        expires_at: string | null
      }>(`/tokens/${id}/expires`, { expires_at: expiresAt })
      .then((r) => r.data),
}
