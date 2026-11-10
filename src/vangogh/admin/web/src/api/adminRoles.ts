import client from './client'

export interface AdminRoleListItem {
  id: number
  code: string
  name: string
  description: string | null
  // 内置角色（如「角色运营」）由系统维护，不可编辑/删除。
  builtin: boolean
  user_count: number
  permission_count: number
}

export interface AdminRoleDetail {
  id: number
  code: string
  name: string
  description: string | null
  builtin: boolean
  permission_codes: string[]
  user_count: number
  created_at: string
  updated_at: string
  created_by: string | null
}

export interface AdminRoleCreateReq {
  code: string
  name: string
  description?: string | null
  permission_codes: string[]
}

export interface AdminRolePatchReq {
  name?: string
  description?: string | null
  permission_codes?: string[]
}

export const adminRolesApi = {
  list: () => client.get<AdminRoleListItem[]>('/admin-roles').then((r) => r.data),
  get: (id: number) =>
    client.get<AdminRoleDetail>(`/admin-roles/${id}`).then((r) => r.data),
  create: (req: AdminRoleCreateReq) =>
    client.post<AdminRoleDetail>('/admin-roles', req).then((r) => r.data),
  patch: (id: number, req: AdminRolePatchReq) =>
    client.patch<AdminRoleDetail>(`/admin-roles/${id}`, req).then((r) => r.data),
  remove: (id: number) =>
    client.delete(`/admin-roles/${id}`).then((r) => r.data),
}
