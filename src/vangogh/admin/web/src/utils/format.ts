import dayjs from 'dayjs'
import relativeTime from 'dayjs/plugin/relativeTime'
import 'dayjs/locale/zh-cn'

dayjs.extend(relativeTime)
dayjs.locale('zh-cn')

/** 千分位整数；null/undefined 显示为破折号，与日期格式化的空值风格一致。 */
export function formatNum(v: number | null | undefined): string {
  return v === null || v === undefined ? '—' : v.toLocaleString('zh-CN')
}

/** 比率 → 百分比。后端的 ok_rate / share / retention_rate 都是 0~1 小数。 */
export function formatPct(v: number | null | undefined, digits = 1): string {
  return v === null || v === undefined ? '—' : `${(v * 100).toFixed(digits)}%`
}

export function formatDateTime(value: string | number | Date | null | undefined): string {
  if (!value) return '-'
  const d = dayjs(value)
  return d.isValid() ? d.format('YYYY-MM-DD HH:mm') : String(value)
}

export function formatDate(value: string | number | Date | null | undefined): string {
  if (!value) return '-'
  const d = dayjs(value)
  return d.isValid() ? d.format('YYYY-MM-DD') : String(value)
}

export function formatRelative(value: string | number | Date | null | undefined): string {
  if (!value) return '-'
  const d = dayjs(value)
  return d.isValid() ? d.fromNow() : String(value)
}

/**
 * 在面向运营的列里把 role_pack 表达成 "code · name"。
 * 兼容三种入参形态：旧接口只有 role_pack_id、新接口同时返回 code/name。
 */
export function formatRolePack(
  obj: {
    role_pack_code?: string | null
    role_pack_name?: string | null
    role_pack_id?: number | null
  } | null | undefined,
): string {
  if (!obj) return '-'
  if (obj.role_pack_code) {
    return obj.role_pack_name
      ? `${obj.role_pack_code} · ${obj.role_pack_name}`
      : obj.role_pack_code
  }
  if (obj.role_pack_id) return `#${obj.role_pack_id}`
  return '-'
}

export function daysUntil(value: string | number | Date | null | undefined): number | null {
  if (!value) return null
  const d = dayjs(value)
  if (!d.isValid()) return null
  return d.diff(dayjs(), 'day')
}

/** daysUntil 的反向：距今已过去几天（负数夹到 0）。无效值同样返回 null，两者口径一致。 */
export function daysSince(value: string | number | Date | null | undefined): number | null {
  const d = daysUntil(value)
  return d === null ? null : Math.max(0, -d)
}

/** 毫秒。空值给 '—'，与 formatNum / formatPct 同一约定。 */
export function formatMs(v: number | null | undefined): string {
  return v == null ? '—' : `${v} ms`
}
