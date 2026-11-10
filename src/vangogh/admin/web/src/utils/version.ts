/**
 * 角色包版本号约定（PRD §5.4）：`YYYY.MM.DD.N`，N 为当日序号。
 */
export const VERSION_RE = /^\d{4}\.\d{2}\.\d{2}\.\d+$/

function todayPrefix(d: Date = new Date()): string {
  const yy = d.getFullYear()
  const mm = String(d.getMonth() + 1).padStart(2, '0')
  const dd = String(d.getDate()).padStart(2, '0')
  return `${yy}.${mm}.${dd}`
}

/**
 * 推荐下一个版本号；可传 `existing` 让函数避开当日已存在的序号。
 *
 * - 不传或为空：返回 `<今日>.1`
 * - 传入历史版本号列表：在当日已用序号最大值上 +1
 */
export function suggestNextVersion(existing: string[] = [], d: Date = new Date()): string {
  const prefix = todayPrefix(d)
  const escape = prefix.replace(/\./g, '\\.')
  const re = new RegExp(`^${escape}\\.(\\d+)$`)
  const used = existing
    .map((v) => v.match(re))
    .filter((m): m is RegExpMatchArray => m !== null)
    .map((m) => parseInt(m[1], 10))
  const next = used.length > 0 ? Math.max(...used) + 1 : 1
  return `${prefix}.${next}`
}
