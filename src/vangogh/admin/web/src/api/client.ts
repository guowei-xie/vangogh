import axios, { isAxiosError } from 'axios'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '../stores/auth'
import router from '../router'
import { humanizeAxiosError } from './errorMessages'
import { appBasePath } from '../utils/appBase'

declare module 'axios' {
  interface AxiosRequestConfig {
    /** 调用方自行汇总展示错误（如批量操作），拦截器不再逐条 toast；401 照常处理 */
    skipErrorToast?: boolean
    /** 登录请求本身：401 表示账号或密码错误，不当作「凭证失效」清登录态 / 跳登录页 */
    isLoginRequest?: boolean
  }
}

const client = axios.create({
  baseURL: `${appBasePath()}/api/v1`,
  timeout: 30_000,
})

client.interceptors.request.use((config) => {
  const auth = useAuthStore()
  const header = auth.authHeader
  if (header) {
    config.headers.set('Authorization', header)
  }
  return config
})

/** 登录失效（拦截器已清凭证、提示并跳登录页）。自行处理错误的调用方据此中止后续请求。 */
export function isAuthExpired(e: unknown): boolean {
  return isAxiosError(e) && e.response?.status === 401
}

client.interceptors.response.use(
  (resp) => resp,
  (err) => {
    if (err.config?.isLoginRequest) {
      // 登录失败由登录页就地展示，不走全局 toast / 跳转。
    } else if (isAuthExpired(err)) {
      const auth = useAuthStore()
      auth.clear()
      ElMessage.error('未登录或凭证已失效')
      if (router.currentRoute.value.path !== '/login') {
        void router.push('/login')
      }
    } else if (!err.config?.skipErrorToast) {
      ElMessage.error(humanizeAxiosError(err, err.message))
    }
    return Promise.reject(err)
  },
)

export default client
