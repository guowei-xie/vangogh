/**
 * 资产全景图的纯逻辑：筛选、邻域、影响面。不碰 G6，便于推理与复用。
 */
import type { AssetGraph, EdgeType, GraphEdge, GraphNode, NodeKind } from '../../api/assetGraph'

export interface GraphFilters {
  kinds: Set<NodeKind>
  edgeTypes: Set<EdgeType>
  /** 只看这些角色包及其关联（空 = 不限） */
  roles: Set<string>
  onlyIssues: boolean
}

export interface VisibleGraph {
  /** 角色包筛选能走到的节点（未选角色包为 null） */
  reach: Set<string> | null
  nodes: GraphNode[]
  edges: GraphEdge[]
  nodeById: Map<string, GraphNode>
  edgeById: Map<string, GraphEdge>
}

/** 非在用状态：一律不展示（带问题的除外——那是要处理的错误） */
export const INACTIVE = new Set(['archived', 'deleted', 'missing', 'disabled'])

/** 去掉无问题的非在用节点及其连边；在入口处做，搜索 / 计数 / 筛选都看不到它们 */
export function dropInactive(graph: AssetGraph): AssetGraph {
  const nodes = graph.nodes.filter((n) => !(INACTIVE.has(n.status) && !n.issues.length))
  const ids = new Set(nodes.map((n) => n.id))
  const edges = graph.edges.filter((e) => ids.has(e.source) && ids.has(e.target))
  return { ...graph, nodes, edges }
}

/** 从选中的角色包出发能走到的节点：它的用户、资产、表、数据源，以及资产之间的引用。 */
function roleReach(graph: AssetGraph, roles: Set<string>): Set<string> {
  const keep = new Set<string>([...roles].map((r) => `role_pack:${r}`))
  for (const e of graph.edges) {
    if (e.type === 'includes' && keep.has(e.source)) keep.add(e.target)
    if (e.type === 'grants' && keep.has(e.target)) keep.add(e.source)
  }
  for (const e of graph.edges) {
    if (e.type === 'stored_in' && keep.has(e.source)) keep.add(e.target)
  }
  return keep
}

/** 挡住某个节点的筛选项；applyFilters 与「跳转时放开筛选」共用这一份规则 */
export type FilterKey = 'kinds' | 'roles' | 'onlyIssues'

type Reach = Set<string> | null
const FILTER_RULES: [FilterKey, (n: GraphNode, f: GraphFilters, reach: Reach) => boolean][] = [
  ['kinds', (n, f) => !f.kinds.has(n.kind)],
  ['roles', (n, _f, reach) => !!reach && !reach.has(n.id)],
  ['onlyIssues', (n, f) => f.onlyIssues && !n.issues.length],
]

export function blockingFilters(n: GraphNode, f: GraphFilters, reach: Reach): FilterKey[] {
  return FILTER_RULES.filter(([, blocks]) => blocks(n, f, reach)).map(([k]) => k)
}

export function applyFilters(graph: AssetGraph, f: GraphFilters): VisibleGraph {
  const reach = f.roles.size ? roleReach(graph, f.roles) : null
  // 逐节点只需「是否被挡」，短路判定、不分配数组
  const nodes = graph.nodes.filter((n) => !FILTER_RULES.some(([, blocks]) => blocks(n, f, reach)))
  const nodeById = new Map(nodes.map((n) => [n.id, n]))
  const edges = graph.edges.filter(
    (e) => f.edgeTypes.has(e.type) && nodeById.has(e.source) && nodeById.has(e.target),
  )
  return { reach, nodes, edges, nodeById, edgeById: new Map(edges.map((e) => [e.id, e])) }
}

/** 无向 N 跳邻域（含自身） */
export function neighborhood(edges: GraphEdge[], start: string, hops: number): Set<string> {
  const adj = new Map<string, string[]>()
  for (const e of edges) {
    ;(adj.get(e.source) ?? adj.set(e.source, []).get(e.source)!).push(e.target)
    ;(adj.get(e.target) ?? adj.set(e.target, []).get(e.target)!).push(e.source)
  }
  let frontier = [start]
  const seen = new Set(frontier)
  for (let i = 0; i < hops; i++) {
    const next: string[] = []
    for (const id of frontier) {
      for (const nb of adj.get(id) ?? []) {
        if (!seen.has(nb)) {
          seen.add(nb)
          next.push(nb)
        }
      }
    }
    frontier = next
  }
  return seen
}

/**
 * 影响面：改动 start 会波及谁。沿「被依赖」方向逆流而上——
 * 数据源 ← 表 ← 角色包 / 数据应用 ← 用户；方法 ← 工作流 ← 角色包 ← 用户。
 *
 * 在**完整图**上算（不受当前筛选影响），否则隐藏了用户类型就会把影响面算小。
 */
const UPSTREAM: ReadonlySet<EdgeType> = new Set([
  'includes', 'stored_in', 'app_uses', 'depends_on', 'mentions', 'grants',
])

export function impactSet(graph: AssetGraph, start: string): Set<string> {
  const rev = new Map<string, string[]>()
  for (const e of graph.edges) {
    if (!UPSTREAM.has(e.type)) continue
    ;(rev.get(e.target) ?? rev.set(e.target, []).get(e.target)!).push(e.source)
  }
  const seen = new Set([start])
  const stack = [start]
  while (stack.length) {
    const id = stack.pop()!
    for (const up of rev.get(id) ?? []) {
      if (!seen.has(up)) {
        seen.add(up)
        stack.push(up)
      }
    }
  }
  return seen
}

export function countKinds(ids: Iterable<string>): Partial<Record<NodeKind, number>> {
  const out: Partial<Record<NodeKind, number>> = {}
  for (const id of ids) {
    const kind = id.slice(0, id.indexOf(':')) as NodeKind
    out[kind] = (out[kind] ?? 0) + 1
  }
  return out
}

/** 高亮集合下的焦点判定：无高亮时全部在焦点内；边要两端都在 */
export const nodeInFocus = (hl: Set<string> | null, id: string) => !hl || hl.has(id)
export const edgeInFocus = (hl: Set<string> | null, e: GraphEdge) =>
  !hl || (hl.has(e.source) && hl.has(e.target))

/** 一组正值的取值区间，预先算好对数归一化所需的量 */
export interface LogRange {
  lo: number
  hi: number
  logLo: number
  /** 1 / ln(hi/lo)；hi==lo 时为 0 */
  invSpan: number
}

export function logRange(values: Iterable<number>): LogRange | null {
  let lo = Infinity
  let hi = -Infinity
  for (const v of values) {
    if (v > 0) {
      lo = Math.min(lo, v)
      hi = Math.max(hi, v)
    }
  }
  if (hi < lo) return null
  return { lo, hi, logLo: Math.log(lo), invSpan: hi > lo ? 1 / Math.log(hi / lo) : 0 }
}

/** 范围内的对数归一化（0~1）：窄区间也拉满差异，跨数量级不全挤在细端。无区间或单值取 0.5 */
export function logT(v: number, r: LogRange | null): number {
  if (!r || !r.invSpan) return 0.5
  return Math.min(1, Math.max(0, (Math.log(v) - r.logLo) * r.invSpan))
}
