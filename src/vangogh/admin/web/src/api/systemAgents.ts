import client from './client'

export interface SystemAgentListItem {
  id: number
  name: string
  version: string
  status: 'draft' | 'active' | 'archived'
  checksum: string
  change_summary: string | null
  updated_by: string | null
  updated_by_display: string | null
  created_at: string
  updated_at: string
}

export interface SystemAgentDetail extends SystemAgentListItem {
  content_md: string
}

export interface SystemAgentCreateReq {
  name: string
  version: string
  content_md: string
  change_summary?: string | null
}

export interface SystemAgentPatchReq {
  content_md?: string
  change_summary?: string | null
}

export const systemAgentsApi = {
  list: (opts?: { name?: string; archived?: boolean }) => {
    const params: Record<string, unknown> = {}
    if (opts?.name) params.name = opts.name
    if (opts?.archived) params.archived = true
    return client
      .get<SystemAgentListItem[]>('/system-agents', { params })
      .then((r) => r.data)
  },
  get: (id: number) =>
    client.get<SystemAgentDetail>(`/system-agents/${id}`).then((r) => r.data),
  create: (req: SystemAgentCreateReq) =>
    client.post<{ id: number }>('/system-agents', req).then((r) => r.data),
  patch: (id: number, req: SystemAgentPatchReq) =>
    client.patch(`/system-agents/${id}`, req).then((r) => r.data),
  // updated_by 由后端从已登录身份注入，前端不再传。
  release: (id: number) =>
    client.post(`/system-agents/${id}/release`, {}).then((r) => r.data),
  archive: (id: number) =>
    client.post(`/system-agents/${id}/archive`).then((r) => r.data),
  restore: (id: number) =>
    client.post(`/system-agents/${id}/restore`).then((r) => r.data),
}
