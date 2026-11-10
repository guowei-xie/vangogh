// 登录凭证持久化层。凭据是登录通道（本地账号 / 飞书 OAuth）签发的会话令牌（Bearer）。
// 令牌是随机 base64url，直接存；exp 取令牌服务端有效期。

const STORAGE_KEY = 'vangogh.auth.v2'

interface Payload {
  token: string
  exp: number
}

export interface PersistedAuth {
  token: string
  exp: number
}

function parse(raw: string | null): Payload | null {
  if (!raw) return null
  try {
    const obj = JSON.parse(raw) as Payload
    if (typeof obj.token !== 'string' || typeof obj.exp !== 'number') return null
    return obj
  } catch {
    return null
  }
}

export function read(): PersistedAuth | null {
  const obj = parse(localStorage.getItem(STORAGE_KEY))
  if (!obj) return null
  if (obj.exp <= Date.now()) {
    localStorage.removeItem(STORAGE_KEY)
    return null
  }
  return { token: obj.token, exp: obj.exp }
}

export function writeToken(token: string, expMs: number): void {
  localStorage.setItem(STORAGE_KEY, JSON.stringify({ token, exp: expMs }))
}

export function clear(): void {
  localStorage.removeItem(STORAGE_KEY)
}
