import client from './client'
import type { BoundRolePackInfo } from './session'

export interface AdminUserListItem {
  id: number
  username: string
  display_name: string
  is_super: boolean
  status: 'active' | 'disabled'
  role_codes: string[]
  bound_role_pack: BoundRolePackInfo | null
  lark_email: string | null
  /** 是否已设置本地登录密码 */
  has_password: boolean
  last_login_at: string | null
  created_at: string
  created_by: string | null
}

export interface AdminUserDetail extends AdminUserListItem {
  permission_codes: string[]
  lark_open_id: string | null
  updated_at: string
}

export interface AdminUserPatchReq {
  display_name?: string
  is_super?: boolean
  status?: 'active' | 'disabled'
  role_codes?: string[]
}

export interface AdminUserCreateReq {
  username: string
  password: string
  display_name?: string | null
  is_super?: boolean
  role_codes?: string[]
}

export interface AdminUserRebindLarkReq {
  lark_open_id?: string | null
  lark_email?: string | null
}

export const adminUsersApi = {
  list: (opts?: { archived?: boolean }) =>
    client
      .get<AdminUserListItem[]>('/admin-users', {
        params: opts?.archived ? { archived: true } : undefined,
      })
      .then((r) => r.data),
  create: (req: AdminUserCreateReq) =>
    client.post<AdminUserDetail>('/admin-users', req).then((r) => r.data),
  resetPassword: (id: number, password: string) =>
    client
      .post<{ id: number; revoked_sessions: number }>(`/admin-users/${id}/reset-password`, {
        password,
      })
      .then((r) => r.data),
  get: (id: number) =>
    client.get<AdminUserDetail>(`/admin-users/${id}`).then((r) => r.data),
  patch: (id: number, req: AdminUserPatchReq) =>
    client.patch<AdminUserDetail>(`/admin-users/${id}`, req).then((r) => r.data),
  rebindLark: (id: number, req: AdminUserRebindLarkReq) =>
    client.post<AdminUserDetail>(`/admin-users/${id}/rebind-lark`, req).then((r) => r.data),
  disable: (id: number) =>
    client.post(`/admin-users/${id}/disable`).then((r) => r.data),
  enable: (id: number) =>
    client.post(`/admin-users/${id}/enable`).then((r) => r.data),
}
