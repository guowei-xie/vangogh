import client from './client'

export interface BoundRolePackInfo {
  id: number
  code: string
  name: string
}

export interface SessionInfo {
  username: string
  display_name: string
  is_super: boolean
  source: 'token'
  user_id: number | null
  permissions: string[]
  // 角色运营绑定：非超管有绑定时非空，反馈池/素材池仅可见该角色包；超管恒为 null。
  bound_role_pack: BoundRolePackInfo | null
}

export const sessionApi = {
  get: () => client.get<SessionInfo>('/session').then((r) => r.data),
}
