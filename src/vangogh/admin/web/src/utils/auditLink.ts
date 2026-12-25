import type { RouteLocationRaw } from 'vue-router'

import type { AuditFilterQuery } from '../api/audit'

/**
 * 从运营分析看板下钻到「审计中心 → 调用明细」的链接。
 *
 * 时间窗用看板当下的绝对 from/to（右开区间，与后端 parse_window 一致），
 * source 由所在视角给出（客户端视角传 client）——视角的数字只统计该来源，下钻过去的条数
 * 才能和看板上的数字对上。参数名与后端 routes/audit.AuditFilter 一一对应。
 */
export type AuditDrill = Pick<
  AuditFilterQuery,
  'source' | 'token_hash' | 'role_code' | 'tool' | 'ok' | 'slow'
> & { from: string; to: string }

export function auditLink(d: AuditDrill): RouteLocationRaw {
  const query: Record<string, string> = {}
  for (const [k, v] of Object.entries(d)) {
    if (v !== undefined && v !== null && v !== '') query[k] = String(v)
  }
  return { path: '/audit', query }
}
