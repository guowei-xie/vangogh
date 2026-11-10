/**
 * 资产全景图的类型元数据与配色。
 *
 * 颜色一律从 styles/tokens.css 的 --ht-graph-* 读取（与 utils/chartTheme.ts 同范式），
 * 按主题缓存，明暗切换时调用方重读后整图重绘。
 */
import type { EdgeType, GraphEdge, IssueCode, NodeKind, Severity } from '../../api/assetGraph'
import { usePreferencesStore } from '../../stores/preferences'
import { staleLabel } from '../../utils/enums'
import { formatNum } from '../../utils/format'

export interface KindMeta {
  label: string
  /** 节点圆内的单字徽标 */
  glyph: string
  /** 基础半径；最终大小再按热度放大 */
  size: number
  /** 力导向分簇锚点（单位圆上的角度，度）；同类节点被拉向同一方位 */
  angle: number
  /** 锚点离中心的相对距离（0~1） */
  ring: number
}

export const KIND_META: Record<NodeKind, KindMeta> = {
  user: { label: '用户', glyph: '人', size: 18, angle: 180, ring: 1 },
  role_pack: { label: '角色包', glyph: '角', size: 30, angle: 0, ring: 0 },
  system_prompt: { label: '系统提示词', glyph: '词', size: 18, angle: 270, ring: 0.6 },
  workflow: { label: '工作流', glyph: '流', size: 20, angle: 315, ring: 0.75 },
  metric: { label: '指标', glyph: '指', size: 18, angle: 345, ring: 0.95 },
  method: { label: '方法论', glyph: '法', size: 18, angle: 15, ring: 0.95 },
  sql_template: { label: 'SQL 模板', glyph: 'S', size: 18, angle: 45, ring: 0.85 },
  table: { label: '数据表', glyph: '表', size: 18, angle: 90, ring: 0.8 },
  data_source: { label: '数据源', glyph: '源', size: 26, angle: 90, ring: 1.25 },
  data_app: { label: '数据应用', glyph: '应', size: 22, angle: 135, ring: 1.1 },
}

export const KIND_ORDER: NodeKind[] = [
  'user', 'role_pack', 'system_prompt', 'workflow', 'metric', 'method',
  'sql_template', 'table', 'data_source', 'data_app',
]

export const EDGE_META: Record<EdgeType, { label: string; hint: string }> = {
  grants: { label: '授权', hint: '用户 → 角色包（含窗口内调用量）' },
  includes: { label: '包含', hint: '角色包 → 资产 / 数据表' },
  stored_in: { label: '存放于', hint: '数据表 → 数据源' },
  app_uses: { label: '应用授权', hint: '数据应用 → 数据表 / SQL 模板' },
  depends_on: { label: '依赖', hint: '工作流 contract 的标准引用键' },
  mentions: { label: '正文提及', hint: '工作流正文里直接写到的 code（虚线）' },
  uses: { label: '直接使用', hint: '用户 → SQL 模板 / 数据表（窗口内调用）' },
}

export const ISSUE_META: Record<IssueCode, { label: string; severity: Severity }> = {
  missing_asset: { label: '引用已删除', severity: 'error' },
  missing_source: { label: '数据源缺失', severity: 'error' },
  archived_in_use: { label: '归档仍被引用', severity: 'error' },
  dangling_ref: { label: 'contract 坏引用', severity: 'error' },
  stale: { label: '快照过时', severity: 'warn' },
  sensitive_unrestricted: { label: '敏感表未限制', severity: 'warn' },
  dangling_mention: { label: '正文提到不存在的 code', severity: 'warn' },
  orphan: { label: '无人引用', severity: 'info' },
  idle_role: { label: '授权了没人用', severity: 'info' },
}

export const SEVERITY_RANK: Record<Severity, number> = { error: 0, warn: 1, info: 2 }

export interface GraphColors {
  theme: string
  kind: Record<NodeKind, string>
  edge: string
  canvas: string
  issue: Record<Severity, string>
  text: string
  primary: string
  cardBg: string
}

let cache: GraphColors | null = null

export function graphColors(): GraphColors {
  const theme = usePreferencesStore().resolvedTheme
  if (cache?.theme === theme) return cache
  const cs = getComputedStyle(document.documentElement)
  const v = (name: string, fallback: string) => cs.getPropertyValue(name).trim() || fallback
  cache = {
    theme,
    kind: Object.fromEntries(
      KIND_ORDER.map((k) => [k, v(`--ht-graph-${k}`, '#6366f1')]),
    ) as Record<NodeKind, string>,
    edge: v('--ht-graph-edge', '#94a3b8'),
    canvas: v('--ht-graph-canvas', '#fbfcfe'),
    issue: {
      error: v('--ht-graph-issue-error', '#dc2626'),
      warn: v('--ht-graph-issue-warn', '#f59e0b'),
      info: v('--ht-graph-issue-info', '#94a3b8'),
    },
    text: v('--ht-text-strong', '#1e293b'),
    primary: v('--el-color-primary', '#6366f1'),
    cardBg: v('--ht-card-bg', '#ffffff'),
  }
  return cache
}

/** 节点最严重的问题级别（无问题返回 null） */
export function worstSeverity(issues: IssueCode[]): Severity | null {
  let best: Severity | null = null
  for (const c of issues) {
    const s = ISSUE_META[c]?.severity
    if (s && (best === null || SEVERITY_RANK[s] < SEVERITY_RANK[best])) best = s
  }
  return best
}

/** 一条关系的简述：类型 · 调用量 · 版本 / 授权 / 过时等标记 */
export function edgeNote(e: GraphEdge): string {
  const parts: string[] = [EDGE_META[e.type].label]
  if (e.calls) parts.push(`${formatNum(e.calls)} 次`)
  if (e.idle) parts.push('未使用')
  if (e.type === 'grants' && e.granted === false) parts.push('无授权')
  if (e.pinned_version) parts.push(`pin ${e.pinned_version}`)
  if (e.draft_only) parts.push('仅草稿')
  if (e.stale) parts.push(staleLabel(e.stale))
  if (e.acl?.denied_columns.length) parts.push(`禁 ${e.acl.denied_columns.length} 列`)
  if (e.acl?.row_filter) parts.push('行过滤')
  if (e.acl?.ungranted) parts.push('网关未授权')
  return parts.join(' · ')
}
