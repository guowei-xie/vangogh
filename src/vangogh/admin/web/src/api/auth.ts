import client from './client'
import { appBasePath } from '../utils/appBase'

export type AuthProvider = 'local' | 'lark'

export interface AuthStatus {
  providers: AuthProvider[]
}

export interface LocalLoginResp {
  token: string
  expires_at: string
}

export const authApi = {
  /** 已启用的登录通道；前端据此渲染本地账号表单 / 飞书登录按钮。 */
  status: () => client.get<AuthStatus>('/auth/status').then((r) => r.data),
  /** 本地账号登录：用户名 + 密码换会话令牌。 */
  localLogin: (username: string, password: string) =>
    client
      .post<LocalLoginResp>(
        '/auth/local/login',
        { username, password },
        { isLoginRequest: true },
      )
      .then((r) => r.data),
  /** 发起飞书登录：整页跳转到后端 login 端点（带回跳目标）。 */
  larkLoginUrl: (redirect: string) =>
    `${appBasePath()}/api/v1/auth/lark/login?redirect=${encodeURIComponent(redirect)}`,
  /** 撤销当前会话令牌（best-effort）。 */
  logout: () => client.post('/auth/logout').then((r) => r.data),
}
