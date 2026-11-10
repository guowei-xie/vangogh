import { defineStore } from 'pinia'
import { sessionApi, type SessionInfo } from '../api/session'
import { authApi } from '../api/auth'
import * as authStorage from './authStorage'

interface AuthState {
  token: string // 登录会话令牌（Bearer）
  exp: number // 令牌过期时刻（ms epoch）
  session: SessionInfo | null
}

// 本地账号 / 飞书 OAuth 登录 → 后端签发会话令牌（Bearer），前端持有并逐请求携带。
// session 信息（is_super / permissions）登录后从 GET /session 加载。
export const useAuthStore = defineStore('auth', {
  state: (): AuthState => {
    const p = authStorage.read()
    return {
      token: p?.token ?? '',
      exp: p?.exp ?? 0,
      session: null,
    }
  },
  getters: {
    isAuthed: (s) => s.token.length > 0,
    authHeader: (s) => (s.token ? `Bearer ${s.token}` : ''),
    permissions: (s) => s.session?.permissions ?? [],
    isSuper: (s) => s.session?.is_super ?? false,
    /** 角色运营的数据域：非空时反馈池/素材池仅显示该角色包（后端已过滤且保证超管恒为 null，前端只做提示）。 */
    scopedRolePack: (s) => s.session?.bound_role_pack ?? null,
  },
  actions: {
    /** 登录成功后存会话令牌（本地登录 / 飞书回调共用）。expiresAt 为 ISO 字符串。 */
    setToken(token: string, expiresAt: string | null) {
      const expMs = expiresAt ? Date.parse(expiresAt) : Date.now() + 15 * 24 * 3600 * 1000
      this.token = token
      this.exp = expMs
      authStorage.writeToken(token, expMs)
    },
    async loadSession() {
      this.session = await sessionApi.get()
    },
    clear() {
      // 顺手请求后端撤销会话令牌（best-effort，失败不阻塞本地清理）。
      if (this.token) {
        void authApi.logout().catch(() => {})
      }
      this.token = ''
      this.session = null
      authStorage.clear()
    },
    /** 鉴权命中：超管 bypass；否则 perm 必须在 session.permissions 内。 */
    hasPerm(perm: string): boolean {
      return this.isSuper || this.permissions.includes(perm)
    },
    /** 鉴权命中任意一个：列表传空数组等价于「无门槛」。 */
    hasAnyPerm(perms: string[]): boolean {
      if (perms.length === 0) return true
      if (this.isSuper) return true
      const own = this.permissions
      return perms.some((p) => own.includes(p))
    },
  },
})
