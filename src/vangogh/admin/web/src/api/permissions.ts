import client from './client'

export interface PermissionItem {
  code: string
  action: 'read' | 'write'
  label_cn: string
}

export interface PermissionGroup {
  module: string
  module_label_cn: string
  permissions: PermissionItem[]
}

export interface PermissionsResp {
  groups: PermissionGroup[]
  codes: string[]
}

// 权限注册表对一个会话生命周期内是静态的；缓存 in-flight promise 让重复 mount 复用。
let _cache: Promise<PermissionsResp> | null = null

export const permissionsApi = {
  get: () => {
    if (_cache === null) {
      _cache = client.get<PermissionsResp>('/permissions').then((r) => r.data)
      // 失败时清缓存，下次重试。
      _cache.catch(() => {
        _cache = null
      })
    }
    return _cache
  },
}
