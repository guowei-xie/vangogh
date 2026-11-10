<template>
  <div class="ag">
    <!-- 顶栏 -->
    <header class="ag-bar">
      <div class="ag-bar__title">
        <h2>资产全景</h2>
        <span class="ag-bar__sub">
          {{ data?.meta.scoped ? '本角色视角' : '用户 · 角色 · 资产 · 数据' }}
        </span>
      </div>
      <el-autocomplete
        v-model="keyword"
        class="ag-search"
        :style="{ width: '260px', flex: 'none' }"
        :fetch-suggestions="suggest"
        :trigger-on-focus="false"
        placeholder="搜索名称或 code"
        clearable
        :prefix-icon="Search"
        value-key="label"
        @select="onPick"
      >
        <template #default="{ item }">
          <div class="ag-sug">
            <span class="ag-dot" :style="{ background: colors.kind[item.kind as NodeKind] }" />
            <span class="ag-sug__label">{{ item.label }}</span>
            <span class="ag-sug__kind">{{ KIND_META[item.kind as NodeKind].label }}</span>
          </div>
        </template>
      </el-autocomplete>
      <div class="ag-bar__spacer" />
      <el-segmented v-model="lens" :options="LENS_OPTIONS" size="default" />
      <el-select v-model="windowDays" class="ag-window" size="default">
        <el-option v-for="d in WINDOW_DAYS" :key="d" :label="`近 ${d} 天`" :value="d" />
      </el-select>
      <el-tooltip content="把每个角色包比生效版本更新的草稿也画进来（点划线）" placement="bottom">
        <el-checkbox v-model="includeDraft" border size="default">含草稿</el-checkbox>
      </el-tooltip>
      <el-tooltip content="适配画布" placement="bottom">
        <el-button :icon="FullScreen" circle @click="fit" />
      </el-tooltip>
      <el-tooltip content="重新加载" placement="bottom">
        <el-button :icon="Refresh" circle :loading="loading" @click="load" />
      </el-tooltip>
    </header>

    <div class="ag-body">
      <!-- 左侧筛选 -->
      <aside class="ag-filter" :class="{ 'is-collapsed': filterCollapsed }">
        <button class="ag-filter__toggle" type="button" @click="filterCollapsed = !filterCollapsed">
          <el-icon><component :is="filterCollapsed ? DArrowRight : DArrowLeft" /></el-icon>
        </button>
        <div v-show="!filterCollapsed" class="ag-filter__inner">
          <section v-if="lens === 'governance'" class="ag-fsec">
            <div class="ag-fsec__title">治理问题 <span>点击逐个定位</span></div>
            <div v-if="!issueGroups.length" class="ag-empty-tip">当前筛选下没有发现问题</div>
            <button
              v-for="g in issueGroups"
              :key="g.code"
              type="button"
              class="ag-issue-row"
              @click="cycleIssue(g.code)"
            >
              <SeverityMark :sev="g.severity" />
              <span class="ag-issue-row__label">{{ g.label }}</span>
              <span class="ag-count">{{ g.count }}</span>
            </button>
          </section>

          <section class="ag-fsec">
            <div class="ag-fsec__title">节点类型 <span>全图数量</span></div>
            <label v-for="k in presentKinds" :key="k" class="ag-check">
              <el-checkbox
                :model-value="kinds.has(k)"
                @update:model-value="toggle(kinds, k)"
              />
              <span class="ag-dot" :style="{ background: colors.kind[k] }" />
              <span class="ag-check__label">{{ KIND_META[k].label }}</span>
              <span class="ag-count">{{ kindCounts[k] ?? 0 }}</span>
            </label>
          </section>

          <section v-if="!data?.meta.scoped && rolePacks.length" class="ag-fsec">
            <div class="ag-fsec__title">角色包</div>
            <el-select
              v-model="roleList"
              multiple
              collapse-tags
              collapse-tags-tooltip
              filterable
              clearable
              placeholder="全部角色包"
              size="small"
            >
              <el-option v-for="r in rolePacks" :key="r.key" :label="r.label" :value="r.key" />
            </el-select>
          </section>

          <section class="ag-fsec">
            <div class="ag-fsec__title">关系</div>
            <label v-for="t in EDGE_ORDER" :key="t" class="ag-check">
              <el-checkbox
                :model-value="edgeTypes.has(t)"
                @update:model-value="toggle(edgeTypes, t)"
              />
              <span class="ag-line" :class="`ag-line--${t}`" />
              <el-tooltip :content="EDGE_META[t].hint" placement="right">
                <span class="ag-check__label">{{ EDGE_META[t].label }}</span>
              </el-tooltip>
            </label>
          </section>

          <section class="ag-fsec">
            <div class="ag-fsec__title">显示</div>
            <div class="ag-switch">
              <span>只看有问题的</span>
              <el-switch v-model="onlyIssues" size="small" />
            </div>
            <div class="ag-switch">
              <span>聚焦深度</span>
              <el-radio-group v-model="hops" size="small">
                <el-radio-button :value="1">1 跳</el-radio-button>
                <el-radio-button :value="2">2 跳</el-radio-button>
              </el-radio-group>
            </div>
          </section>
        </div>
      </aside>

      <!-- 画布 -->
      <main class="ag-stage">
        <div ref="containerRef" class="ag-canvas" />
        <div v-if="loading && !data" class="ag-overlay">
          <el-icon class="is-loading"><Loading /></el-icon> 正在组装全景图…
        </div>
        <div v-else-if="loadError" class="ag-overlay">
          <span>{{ loadError }}</span>
          <el-button size="small" @click="load">重试</el-button>
        </div>
        <div v-else-if="data && !visible.nodes.length" class="ag-overlay">
          当前筛选下没有节点
        </div>
        <div class="ag-topleft">
          <ScopeSummary
            v-if="visible.nodes.length || scopeMode === 'impact'"
            :mode="scopeMode"
            :scope-label="scopeLabel"
            :nodes="scopeNodes"
            :linked="scopeMode === 'focus' ? highlight : null"
            :visible-ids="visible.nodeById"
            :target="selected"
            :hops="hops"
            :pinned-kinds="pinnedKinds"
            @pick="(id: string) => select(id, true)"
            @clear="select(null)"
            @exit-impact="mode = 'focus'"
          />
          <div v-if="largeHint" class="ag-hint">
            节点较多，已默认隐藏「用户」。可在左侧勾选显示。
            <el-button text size="small" @click="largeHint = false">知道了</el-button>
          </div>
        </div>
        <footer class="ag-stats">
          <span>节点 <b>{{ visible.nodes.length }}</b> / {{ data?.nodes.length ?? 0 }}</span>
          <span>关系 <b>{{ visible.edges.length }}</b></span>
          <span>问题 <b>{{ visibleIssueCount }}</b></span>
          <span v-if="data">热度窗口 {{ windowLabel }}</span>
          <span v-if="heatRangeLabel" title="粗细只在当前范围内比较：有选中时取高亮部分，否则取筛选后的可见图">
            粗细按当前范围 <b>{{ heatRangeLabel }}</b>
          </span>
          <span class="ag-stats__tip">滚轮缩放 · 拖拽画布 · 点击节点聚焦 · 点空白复位</span>
        </footer>
      </main>

      <NodeDetailPanel
        v-if="selected"
        :node="selected"
        :neighbors="selectedNeighbors"
        :issues="selectedIssues"
        :impact-active="mode === 'impact'"
        @close="select(null)"
        @impact="mode = mode === 'impact' ? 'focus' : 'impact'"
        @focus="(id: string) => select(id, true)"
      />
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  DArrowLeft,
  DArrowRight,
  FullScreen,
  Loading,
  Refresh,
  Search,
} from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import Fuse from 'fuse.js'
import dayjs from 'dayjs'
import { CanvasEvent, Graph, GraphEvent, NodeEvent } from '@antv/g6'
import type { EdgeData, IElementEvent, NodeData } from '@antv/g6'
import {
  assetGraphApi,
  type AssetGraph,
  type EdgeType,
  type GraphEdge,
  type GraphNode,
  type IssueCode,
  type NodeKind,
  type WindowDays,
  WINDOW_DAYS,
} from '../../api/assetGraph'
import { humanizeAxiosError } from '../../api/errorMessages'
import { usePreferencesStore } from '../../stores/preferences'
import { formatNum } from '../../utils/format'
import NodeDetailPanel from './NodeDetailPanel.vue'
import ScopeSummary, { type ScopeMode } from './ScopeSummary.vue'
import SeverityMark from './SeverityMark.vue'
import {
  EDGE_META,
  ISSUE_META,
  KIND_META,
  KIND_ORDER,
  SEVERITY_RANK,
  edgeNote,
  graphColors,
  worstSeverity,
} from './graphTheme'
import {
  INACTIVE,
  applyFilters,
  countKinds,
  dropInactive,
  edgeInFocus,
  impactSet,
  logRange,
  logT,
  type LogRange,
  neighborhood,
  nodeInFocus,
  blockingFilters,
  type FilterKey,
  type GraphFilters,
  type VisibleGraph,
} from './graphModel'

type Lens = 'overview' | 'governance' | 'heat'
const LENS_OPTIONS: { label: string; value: Lens }[] = [
  { label: '概览', value: 'overview' },
  { label: '治理', value: 'governance' },
  { label: '热度', value: 'heat' },
]
const EDGE_ORDER: EdgeType[] = [
  'grants', 'includes', 'depends_on', 'mentions', 'stored_in', 'app_uses', 'uses',
]
const DEFAULT_EDGES: EdgeType[] = EDGE_ORDER.filter((t) => t !== 'uses')
/** 缩放到这个级别以上才显示全部节点标签；之下只显示骨架节点（角色包 / 数据源 / 应用） */
const LABEL_ZOOM = 1.1
const ALWAYS_LABEL = new Set<NodeKind>(['role_pack', 'data_source', 'data_app'])
const LARGE_GRAPH = 600
/** 影响面里即使波及 0 个也要列出的类型（限整图里存在的）：「波及几个角色包 / 用户 / 工作流 / 数据应用」是最常问的 */
const IMPACT_KINDS: NodeKind[] = ['role_pack', 'user', 'workflow', 'data_app']

const route = useRoute()
const router = useRouter()
const prefs = usePreferencesStore()

// ------------------------------------------------------------ 状态（与 URL 同步）
const q = route.query
const csv = (v: unknown) => (typeof v === 'string' && v ? v.split(',') : null)
const windowDays = ref<WindowDays>(WINDOW_DAYS.find((d) => String(d) === q.w) ?? 30)
const includeDraft = ref(q.draft === '1')
const lens = ref<Lens>(LENS_OPTIONS.find((o) => o.value === q.lens)?.value ?? 'overview')
const kindsFromUrl = csv(q.kinds) as NodeKind[] | null
const kinds = reactive(new Set<NodeKind>(kindsFromUrl ?? KIND_ORDER))
const edgeTypes = reactive(new Set<EdgeType>((csv(q.edges) as EdgeType[] | null) ?? DEFAULT_EDGES))
const roleList = ref<string[]>(csv(q.roles) ?? [])
const onlyIssues = ref(q.issues === '1')
const hops = ref<1 | 2>(q.hops === '2' ? 2 : 1)
const selectedId = ref<string | null>(typeof q.focus === 'string' ? q.focus : null)
const mode = ref<'focus' | 'impact'>('focus')
const filterCollapsed = ref(false)
const largeHint = ref(false)
const keyword = ref('')

function toggle<T>(set: Set<T>, v: T) {
  if (set.has(v)) set.delete(v)
  else set.add(v)
}

watch(
  [windowDays, includeDraft, lens, () => [...kinds], () => [...edgeTypes], roleList, onlyIssues, hops, selectedId],
  () => {
    const query: Record<string, string> = {}
    if (windowDays.value !== 30) query.w = String(windowDays.value)
    if (includeDraft.value) query.draft = '1'
    if (lens.value !== 'overview') query.lens = lens.value
    if (kinds.size !== KIND_ORDER.length) query.kinds = KIND_ORDER.filter((k) => kinds.has(k)).join(',')
    const edges = EDGE_ORDER.filter((t) => edgeTypes.has(t))
    if (edges.join() !== DEFAULT_EDGES.join()) query.edges = edges.join(',')
    if (roleList.value.length) query.roles = roleList.value.join(',')
    if (onlyIssues.value) query.issues = '1'
    if (hops.value === 2) query.hops = '2'
    if (selectedId.value) query.focus = selectedId.value
    void router.replace({ query })
  },
  { deep: true },
)

// ------------------------------------------------------------ 数据
const data = shallowRef<AssetGraph | null>(null)
const loading = ref(false)
const loadError = ref('')

// 请求序号：连切窗口会并发多个重聚合请求，只认最后一次发出的
let loadSeq = 0
async function load() {
  const seq = ++loadSeq
  loading.value = true
  loadError.value = ''
  try {
    const g = await assetGraphApi.get({
      window_days: windowDays.value,
      include_draft: includeDraft.value,
    })
    if (seq !== loadSeq) return
    // 大图首屏默认先藏用户（URL 显式指定过类型时尊重 URL）
    if (!data.value && !kindsFromUrl && g.nodes.length > LARGE_GRAPH) {
      kinds.delete('user')
      largeHint.value = true
    }
    data.value = dropInactive(g)
  } catch (e) {
    if (seq === loadSeq) loadError.value = humanizeAxiosError(e, '加载失败')
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}
watch([windowDays, includeDraft], load)

const colors = computed(() => graphColors())
const nodeById = computed(() => new Map((data.value?.nodes ?? []).map((n) => [n.id, n])))
const kindCounts = computed(() => countKinds((data.value?.nodes ?? []).map((n) => n.id)))
// 图里一个都没有的类型不进筛选（如绑定运营视角下的数据应用）
const presentKinds = computed(() => KIND_ORDER.filter((k) => kindCounts.value[k]))
const rolePacks = computed(() =>
  (data.value?.nodes ?? []).filter((n) => n.kind === 'role_pack').sort((a, b) => a.label.localeCompare(b.label)),
)

// 只有热度透镜改变可见结构（加 uses 边）；概览 ↔ 治理切换不必重算筛选
const heat = computed(() => lens.value === 'heat')
const filters = computed<GraphFilters>(() => ({
  kinds,
  edgeTypes: heat.value ? new Set([...edgeTypes, 'uses' as EdgeType]) : edgeTypes,
  roles: new Set(roleList.value),
  onlyIssues: onlyIssues.value,
}))
const visible = computed<VisibleGraph>(() => {
  if (!data.value) return { reach: null, nodes: [], edges: [], nodeById: new Map(), edgeById: new Map() }
  return applyFilters(data.value, filters.value)
})

const visibleIssueCount = computed(() =>
  (data.value?.issues ?? []).filter((i) => visible.value.nodeById.has(i.node_id)).length,
)

const issueGroups = computed(() => {
  const counts = new Map<IssueCode, number>()
  for (const i of data.value?.issues ?? []) {
    if (visible.value.nodeById.has(i.node_id)) counts.set(i.code, (counts.get(i.code) ?? 0) + 1)
  }
  return [...counts.entries()]
    .map(([code, count]) => ({ code, count, ...ISSUE_META[code] }))
    .sort((a, b) => SEVERITY_RANK[a.severity] - SEVERITY_RANK[b.severity] || b.count - a.count)
})

const issueCursor = new Map<IssueCode, number>()
function cycleIssue(code: IssueCode) {
  const ids = [...new Set((data.value?.issues ?? []).filter((i) => i.code === code).map((i) => i.node_id))]
    .filter((id) => visible.value.nodeById.has(id))
  if (!ids.length) return
  const idx = ((issueCursor.get(code) ?? -1) + 1) % ids.length
  issueCursor.set(code, idx)
  select(ids[idx], true)
}

const windowLabel = computed(() => {
  const m = data.value?.meta
  if (!m) return ''
  return `${dayjs(m.window_start).format('MM-DD')} ~ ${dayjs(m.window_end).format('MM-DD')}`
})

// ------------------------------------------------------------ 选中 / 聚焦 / 影响面
const selected = computed(() => (selectedId.value ? nodeById.value.get(selectedId.value) ?? null : null))

const selectedNeighbors = computed(() => {
  const id = selectedId.value
  if (!id) return []
  const out: { node: GraphNode; edge: GraphEdge }[] = []
  for (const e of visible.value.edges) {
    if (e.source === id || e.target === id) {
      const other = visible.value.nodeById.get(e.source === id ? e.target : e.source)
      if (other) out.push({ node: other, edge: e })
    }
  }
  return out
})

const selectedIssues = computed(() =>
  (data.value?.issues ?? [])
    .filter((i) => i.node_id === selectedId.value)
    .sort((a, b) => SEVERITY_RANK[a.severity] - SEVERITY_RANK[b.severity]),
)

const impactIds = computed(() =>
  mode.value === 'impact' && selectedId.value && data.value
    ? impactSet(data.value, selectedId.value)
    : null,
)

/** 当前高亮集合：影响面 > 聚焦邻域 > 无 */
const highlight = computed<Set<string> | null>(() => {
  if (impactIds.value) return impactIds.value
  if (!selectedId.value || !visible.value.nodeById.has(selectedId.value)) return null
  return neighborhood(visible.value.edges, selectedId.value, hops.value)
})

// ------------------------------------------------------------ 范围摘要
// 第一层是筛选后的可见图；聚焦 / 影响面叠加在上面，名单仍可浏览整个范围
const scopeMode = computed<ScopeMode>(() =>
  impactIds.value ? 'impact' : highlight.value ? 'focus' : 'none',
)
// 影响面按整图数（与 impactSet 同口径，不因筛选算小），被筛掉的在名单里置灰
const scopeNodes = computed(() => {
  const ids = impactIds.value
  if (!ids) return visible.value.nodes
  return [...ids].flatMap((id) => (id === selectedId.value ? [] : nodeById.value.get(id) ?? []))
})
const NO_KINDS: NodeKind[] = []
const pinnedKinds = computed(() =>
  scopeMode.value === 'impact' ? IMPACT_KINDS.filter((k) => kindCounts.value[k]) : NO_KINDS,
)
const scopeLabel = computed(() => {
  let s = '全部角色包'
  if (data.value?.meta.scoped) s = '本角色'
  else if (roleList.value.length) {
    const names = roleList.value.map((k) => nodeById.value.get(`role_pack:${k}`)?.label ?? k)
    s = `角色包：${names.length > 2 ? `${names[0]} 等 ${names.length} 个` : names.join('、')}`
  }
  return onlyIssues.value ? `${s} · 仅有问题` : s
})

/** 每种筛选怎么放开、放开后怎么告诉用户；挡不挡的判定在 graphModel.blockingFilters */
const RELAX: Record<FilterKey, { apply: (n: GraphNode) => void; label: (n: GraphNode) => string }> = {
  kinds: { apply: (n) => kinds.add(n.kind), label: (n) => `类型「${KIND_META[n.kind].label}」` },
  roles: { apply: () => (roleList.value = []), label: () => '角色包筛选' },
  onlyIssues: { apply: () => (onlyIssues.value = false), label: () => '只看有问题的' },
}

function select(id: string | null, center = false) {
  const n = id && data.value && !visible.value.nodeById.has(id) ? nodeById.value.get(id) : null
  if (n) {
    // 搜索跳转到被筛掉的节点：只放开真正挡住它的筛选，并告诉用户放开了什么
    const blocked = blockingFilters(n, filters.value, visible.value.reach)
    for (const k of blocked) RELAX[k].apply(n)
    if (blocked.length) {
      ElMessage.info(`为显示「${n.label}」已放开：${blocked.map((k) => RELAX[k].label(n)).join('、')}`)
    }
  }
  if (id !== selectedId.value) mode.value = 'focus'
  selectedId.value = id
  if (id && center) pendingCenter = id
}

// ------------------------------------------------------------ 搜索
const fuse = computed(
  () => new Fuse(data.value?.nodes ?? [], { keys: ['label', 'key'], threshold: 0.35, ignoreLocation: true }),
)
function suggest(text: string, cb: (items: GraphNode[]) => void) {
  cb(text ? fuse.value.search(text, { limit: 12 }).map((r) => r.item) : [])
}
function onPick(item: Record<string, unknown>) {
  select(item.id as string, true)
  keyword.value = ''
}

// ------------------------------------------------------------ G6
const containerRef = ref<HTMLDivElement | null>(null)
let graph: Graph | null = null
let ro: ResizeObserver | null = null
let pendingCenter: string | null = null
let zoomedIn = false
let renderSeq = 0

const truncate = (s: string, n = 16) => (s.length > n ? `${s.slice(0, n - 1)}…` : s)

// 热度粗细按「当前关注范围」定标：有选中 / 影响面时取高亮集合，否则取筛选后的可见图。
// 全局固定尺会把局部的 50 次与 200 次压成同一粗细，没法比较。
// 焦点外（淡化）的元素仍按整张可见图定标，不被钳到焦点区间的两端、随每次选中跳变。
const heatRange = computed(() => {
  if (!heat.value) return null
  const hl = highlight.value
  const v = visible.value
  const edgeAll = logRange(v.edges.map((e) => e.calls ?? 0))
  const nodeAll = logRange(v.nodes.map((n) => n.metrics.calls ?? 0))
  if (!hl) return { edge: edgeAll, node: nodeAll, edgeAll, nodeAll }
  return {
    edge: logRange(v.edges.filter((e) => edgeInFocus(hl, e)).map((e) => e.calls ?? 0)),
    node: logRange(v.nodes.filter((n) => nodeInFocus(hl, n.id)).map((n) => n.metrics.calls ?? 0)),
    edgeAll,
    nodeAll,
  }
})

const heatRangeLabel = computed(() => {
  const r = heatRange.value
  const fmt = (x: LogRange | null) =>
    x && (x.lo === x.hi ? formatNum(x.lo) : `${formatNum(x.lo)}–${formatNum(x.hi)}`)
  const parts = [
    r?.edge && `边 ${fmt(r.edge)}`,
    r?.node && `节点 ${fmt(r.node)}`,
  ].filter(Boolean)
  return parts.length ? `${parts.join(' · ')} 次` : ''
})

/** 热度节点的最大尺寸：布局碰撞半径按它预留，选中后节点放大也不会压住邻居 */
const HEAT_MAX = 1.6

function nodeSize(n: GraphNode): number {
  const base = KIND_META[n.kind].size
  if (heat.value && n.metrics.calls !== undefined) {
    const calls = n.metrics.calls
    if (!calls) return Math.round(base * 0.55) // 比区间最小值再小一档，「没用」与「用得少」分得开
    const r = nodeInFocus(highlight.value, n.id) ? heatRange.value?.node : heatRange.value?.nodeAll
    return Math.round(base * (0.7 + logT(calls, r ?? null) * (HEAT_MAX - 0.7)))
  }
  if (n.kind === 'role_pack') return base + Math.min(14, (n.metrics.grant_count ?? 0) * 1.5)
  return base
}

function nodeStyle(n: GraphNode): Record<string, unknown> {
  const c = colors.value
  const size = nodeSize(n)
  const hl = highlight.value
  const inFocus = nodeInFocus(hl, n.id)
  const sev = worstSeverity(n.issues)
  const inactive = INACTIVE.has(n.status)
  let fill = c.kind[n.kind]
  let opacity = 1
  let stroke = c.cardBg
  let lineWidth = 2
  let lineDash: number[] | undefined
  let halo = false
  let haloStroke = c.primary

  if (inactive) {
    lineDash = [3, 2]
    stroke = sev ? c.issue[sev] : c.edge
    opacity = 0.75
  }
  if (lens.value === 'governance') {
    if (sev) {
      halo = true
      haloStroke = c.issue[sev]
    } else {
      fill = c.edge
      opacity = 0.22
    }
  } else if (heat.value && n.metrics.calls === 0) {
    opacity = 0.3
  }
  if (!inFocus) opacity = 0.07
  else if (hl) opacity = Math.max(opacity, 0.85) // 聚焦集合内的节点不受透镜淡化
  if (n.id === selectedId.value) {
    halo = true
    haloStroke = c.primary
  }
  const showLabel =
    inFocus && (ALWAYS_LABEL.has(n.kind) || zoomedIn || (hl !== null && hl.size <= 80))

  return {
    size,
    fill,
    stroke,
    lineWidth,
    lineDash,
    opacity,
    halo,
    haloStroke,
    haloLineWidth: 10,
    haloStrokeOpacity: 0.28,
    cursor: 'pointer',
    iconText: KIND_META[n.kind].glyph,
    iconFill: '#ffffff',
    iconFontSize: Math.max(10, size * 0.42),
    iconFontWeight: 600,
    labelText: showLabel ? truncate(n.label) : '',
    labelFill: c.text,
    labelFontSize: n.kind === 'role_pack' ? 12 : 11,
    labelFontWeight: n.kind === 'role_pack' ? 600 : 400,
    labelPlacement: 'bottom',
    labelOffsetY: 2,
    labelBackground: true,
    labelBackgroundFill: c.canvas,
    labelBackgroundOpacity: 0.85,
    labelBackgroundRadius: 3,
    labelPadding: [0, 3],
  }
}

function edgeStyle(e: GraphEdge): Record<string, unknown> {
  const c = colors.value
  const hl = highlight.value
  const inFocus = edgeInFocus(hl, e)
  let stroke = c.edge
  let lineWidth = 1
  let opacity = 0.4
  let lineDash: number[] | undefined
  if (e.type === 'mentions') lineDash = [4, 4]
  if (e.draft_only) lineDash = [2, 3]
  if (e.idle) lineDash = [1, 3]
  if (e.stale) stroke = c.issue.warn
  if (heat.value) {
    const calls = e.calls ?? 0
    if (calls) {
      lineWidth = 1.5 + logT(calls, (inFocus ? heatRange.value?.edge : heatRange.value?.edgeAll) ?? null) * 7
      stroke = c.primary
      opacity = e.type === 'uses' ? 0.3 : 0.55
    } else {
      opacity = 0.15
    }
  } else if (lens.value === 'governance') {
    opacity = e.stale ? 0.8 : 0.15
  }
  if (hl) {
    opacity = inFocus ? 0.9 : 0.03
    if (inFocus && !e.stale) stroke = c.primary
  }
  return { stroke, lineWidth, opacity, lineDash, endArrow: true, endArrowSize: 5 }
}

function layoutOptions(n: number) {
  // 每类节点一个锚点：角色包居中，用户在左，内容资产扇形在右，数据层在下——
  // 力导向仍然自由收敛，只是被锚点轻轻拉开，避免全部缠成一团。
  const R = 140 + Math.sqrt(n) * 36
  const anchor = (id: string | number): [number, number] => {
    const s = String(id)
    const kind = s.slice(0, s.indexOf(':')) as NodeKind
    const m = KIND_META[kind] ?? KIND_META.table
    const rad = (m.angle * Math.PI) / 180
    return [Math.cos(rad) * R * m.ring, Math.sin(rad) * R * m.ring]
  }
  const radius = (id: string | number) => {
    const node = nodeById.value.get(String(id))
    // 角色包常驻标签，碰撞半径放大给标签留位
    const pad = node?.kind === 'role_pack' ? 46 : 16
    if (!node) return 10 + pad
    const size = heat.value && node.metrics.calls ? KIND_META[node.kind].size * HEAT_MAX : nodeSize(node)
    return size / 2 + pad
  }
  const edgeType = new Map(visible.value.edges.map((e) => [e.id, e.type]))
  // 「直接使用」边只表达热度，不参与拉扯，切到热度透镜时布局骨架保持不变
  const LINK_STRENGTH: Partial<Record<EdgeType, number>> = { uses: 0, mentions: 0.05, grants: 0.15 }
  return {
    type: 'd3-force',
    animation: false,
    center: false,
    link: {
      distance: 70,
      strength: (e: { id: string }) => LINK_STRENGTH[edgeType.get(String(e.id))!] ?? 0.2,
    },
    manyBody: { strength: -140, distanceMax: 500 },
    collide: { radius: (d: { id: string }) => radius(d.id), strength: 0.9 },
    x: { x: (d: { id: string }) => anchor(d.id)[0], strength: 0.09 },
    y: { y: (d: { id: string }) => anchor(d.id)[1], strength: 0.09 },
    alphaDecay: 0.035,
  }
}

const esc = (s: string) => s.replace(/[&<>"]/g, (ch) => `&#${ch.charCodeAt(0)};`)

function tooltipHtml(n: GraphNode): string {
  const m = n.metrics
  const bits: string[] = []
  if (m.calls !== undefined) bits.push(`调用 ${m.calls}`)
  if (m.ref_count !== undefined) bits.push(`被 ${m.ref_count} 个角色引用`)
  if (m.grant_count !== undefined) bits.push(`${m.grant_count} 人授权`)
  const issues = n.issues.map((i) => ISSUE_META[i]?.label ?? i)
  return `<div class="ag-tip">
    <div class="ag-tip__kind">${KIND_META[n.kind].label}</div>
    <div class="ag-tip__name">${esc(n.label)}</div>
    ${bits.length ? `<div class="ag-tip__meta">${bits.join(' · ')}</div>` : ''}
    ${issues.length ? `<div class="ag-tip__issue">${issues.map(esc).join('、')}</div>` : ''}
  </div>`
}

function edgeTooltipHtml(e: GraphEdge): string {
  const name = (id: string) => esc(nodeById.value.get(id)?.label ?? id)
  return `<div class="ag-tip">
    <div class="ag-tip__kind">关系</div>
    <div class="ag-tip__name">${name(e.source)} → ${name(e.target)}</div>
    <div class="ag-tip__meta">${esc(edgeNote(e))}</div>
  </div>`
}

function createGraph() {
  if (!containerRef.value) return
  graph = new Graph({
    container: containerRef.value,
    autoResize: false,
    animation: false,
    zoomRange: [0.08, 4],
    node: { type: 'circle' },
    edge: { type: 'line' },
    behaviors: [
      'drag-canvas',
      { type: 'zoom-canvas', sensitivity: 1.2 },
      { type: 'drag-element-force', fixed: false },
    ],
    plugins: [
      {
        type: 'tooltip',
        key: 'tip',
        trigger: 'hover',
        // 淡化的焦点外边几乎看不见，不弹提示免得盖住正在看的子图
        enable: (e: IElementEvent) => {
          if (e.targetType === 'node') return true
          const edge = e.targetType === 'edge' && visible.value.edgeById.get(String(e.target.id))
          return !!edge && edgeInFocus(highlight.value, edge)
        },
        getContent: async (e: IElementEvent, items: (NodeData | EdgeData)[]) => {
          const id = items[0] && String(items[0].id)
          if (e.targetType === 'edge') {
            const edge = id ? visible.value.edgeById.get(id) : undefined
            return edge ? edgeTooltipHtml(edge) : ''
          }
          const n = id ? nodeById.value.get(id) : undefined
          return n ? tooltipHtml(n) : ''
        },
      },
      {
        type: 'minimap',
        key: 'minimap',
        size: [168, 104],
        position: 'right-bottom',
        padding: 8,
        containerStyle: {
          margin: '0 12px 12px 0',
          border: '1px solid var(--ht-card-border)',
          borderRadius: '10px',
          background: 'var(--ht-card-bg)',
          boxShadow: 'var(--ht-shadow-sm)',
          overflow: 'hidden',
        },
        maskStyle: {
          border: '1.5px solid var(--el-color-primary)',
          borderRadius: '4px',
          background: 'rgba(99, 102, 241, 0.06)',
        },
      },
    ],
  })
  graph.on(NodeEvent.CLICK, (e: IElementEvent) => select(String(e.target.id)))
  graph.on(CanvasEvent.CLICK, () => select(null))
  graph.on(GraphEvent.AFTER_TRANSFORM, () => {
    let z = 1
    try {
      z = graph?.getZoom() ?? 1
    } catch {
      return // 首次 render 前视口尚未就绪
    }
    const next = z >= LABEL_ZOOM
    if (next !== zoomedIn) {
      zoomedIn = next
      void restyle()
    }
  })
}

/** 数据变化：整图重设 + 重新布局（沿用已有节点位置作为初值，保持画面稳定） */
async function rebuild() {
  if (!graph) return
  const my = ++renderSeq
  const prev = new Map<string, [number, number]>()
  for (const d of graph.getNodeData()) {
    const s = d.style as { x?: number; y?: number } | undefined
    if (s?.x !== undefined && s?.y !== undefined) prev.set(String(d.id), [s.x, s.y])
  }
  const v = visible.value
  const nodes: NodeData[] = v.nodes.map((n) => {
    const p = prev.get(n.id)
    return { id: n.id, style: { ...nodeStyle(n), ...(p ? { x: p[0], y: p[1] } : {}) } }
  })
  const edges: EdgeData[] = v.edges.map((e) => ({
    id: e.id, source: e.source, target: e.target, style: edgeStyle(e),
  }))
  graph.setData({ nodes, edges })
  graph.setLayout(layoutOptions(v.nodes.length) as never)
  await graph.render()
  if (my !== renderSeq) return
  if (pendingCenter && v.nodeById.has(pendingCenter)) {
    await centerOn(pendingCenter)
  } else {
    // 结构变化后整图可能漂移：重新适配视口（首屏不做动画）
    await fitCapped(prev.size ? { duration: 300 } : false)
  }
}

/** 只改视觉编码（透镜 / 聚焦 / 缩放 / 主题），不动位置 */
async function restyle() {
  if (!graph || !graph.getNodeData().length) return
  const v = visible.value
  graph.updateData({
    nodes: v.nodes.filter((n) => graph!.hasNode(n.id)).map((n) => ({ id: n.id, style: nodeStyle(n) })),
    edges: v.edges.filter((e) => graph!.hasEdge(e.id)).map((e) => ({ id: e.id, style: edgeStyle(e) })),
  })
  await graph.draw()
  if (pendingCenter) await centerOn(pendingCenter)
}

async function centerOn(id: string) {
  pendingCenter = null
  if (graph?.hasNode(id)) await graph.focusElement(id, { duration: 400, easing: 'ease-in-out' })
}

/** 适配视口，但节点少时不放大到超过 1:1（否则标签被放得很大、互相压住） */
async function fitCapped(animation: false | { duration: number }) {
  if (!graph) return
  await graph.fitView({ when: 'always', direction: 'both' }, animation)
  if (graph.getZoom() > 1) await graph.zoomTo(1, false)
}

function fit() {
  void fitCapped({ duration: 300 })
}

// 结构变化 → 重布局；视觉变化 → 重绘
const structureKey = computed(() => {
  const v = visible.value
  return `${v.nodes.map((n) => n.id).join(',')}|${v.edges.map((e) => e.id).join(',')}`
})
// 一个 watcher 二选一：结构与视觉常在同一轮变化（如选中时改筛选、切热度透镜），
// rebuild 的 setData 已带上最新样式，不必再整图 restyle 重绘一次
let renderedKey = ''
watch(
  [structureKey, highlight, lens, () => prefs.resolvedTheme, selectedId],
  () => {
    if (structureKey.value !== renderedKey) {
      renderedKey = structureKey.value
      void rebuild()
    } else {
      void restyle()
    }
  },
)

onMounted(async () => {
  await nextTick()
  createGraph()
  if (containerRef.value) {
    ro = new ResizeObserver(() => {
      const el = containerRef.value
      if (graph && el && el.clientWidth && el.clientHeight) graph.resize(el.clientWidth, el.clientHeight)
    })
    ro.observe(containerRef.value)
  }
  if (selectedId.value) pendingCenter = selectedId.value
  await load()
})

onBeforeUnmount(() => {
  ro?.disconnect()
  graph?.destroy()
  graph = null
})
</script>

<style scoped>
.ag {
  /* 左栏折叠按钮伸进画布的宽度；画布左上角的浮层按它让位 */
  --ag-toggle-overhang: 11px;
  display: flex;
  flex-direction: column;
  /* 撑满内容区：顶栏 + 面包屑之外的高度，画布要尽可能大 */
  height: calc(100vh - 96px);
  min-height: 520px;
  background: var(--ht-card-bg);
  border: 1px solid var(--ht-card-border);
  border-radius: var(--ht-radius-xl);
  overflow: hidden;
}
.ag-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--ht-space-3);
  padding: var(--ht-space-3) var(--ht-space-4);
  border-bottom: 1px solid var(--ht-card-border);
}
.ag-bar__title {
  display: flex;
  align-items: baseline;
  gap: var(--ht-space-2);
}
.ag-bar__title h2 {
  margin: 0;
  font-size: var(--ht-font-size-lg);
  font-weight: 600;
  color: var(--ht-text-strong);
}
.ag-bar__sub {
  font-size: var(--ht-font-size-xs);
  color: var(--ht-text-muted);
}
.ag-bar__spacer {
  flex: 1;
}
.ag-window {
  width: 110px;
}
.ag-sug {
  display: flex;
  align-items: center;
  gap: var(--ht-space-2);
}
.ag-sug__label {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ag-sug__kind {
  font-size: var(--ht-font-size-xs);
  color: var(--ht-text-muted);
}
.ag-body {
  flex: 1;
  min-height: 0;
  display: flex;
}
.ag-filter {
  position: relative;
  flex: none;
  width: 232px;
  border-right: 1px solid var(--ht-card-border);
  transition: width 0.2s ease;
}
.ag-filter.is-collapsed {
  width: 20px;
}
.ag-filter__toggle {
  position: absolute;
  top: 12px;
  right: calc(-1 * var(--ag-toggle-overhang));
  z-index: 2;
  display: grid;
  place-items: center;
  width: 22px;
  height: 22px;
  padding: 0;
  border: 1px solid var(--ht-card-border);
  border-radius: 50%;
  background: var(--ht-card-bg);
  color: var(--ht-text-muted);
  cursor: pointer;
  box-shadow: var(--ht-shadow-sm);
}
.ag-filter__inner {
  height: 100%;
  overflow-y: auto;
  padding: var(--ht-space-3) var(--ht-space-4) var(--ht-space-4);
}
.ag-fsec + .ag-fsec {
  margin-top: var(--ht-space-5);
}
.ag-fsec__title {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  margin-bottom: var(--ht-space-2);
  font-size: var(--ht-font-size-xs);
  font-weight: 600;
  color: var(--ht-text-muted);
  letter-spacing: 0.04em;
}
.ag-fsec__title span {
  font-weight: 400;
  letter-spacing: 0;
}
.ag-check {
  display: flex;
  align-items: center;
  gap: var(--ht-space-2);
  height: 28px;
  font-size: var(--ht-font-size-sm);
  color: var(--ht-text-regular);
  cursor: pointer;
}
.ag-check :deep(.el-checkbox) {
  height: auto;
  margin-right: 0;
}
.ag-check__label {
  flex: 1;
}
.ag-count {
  font-size: var(--ht-font-size-xs);
  color: var(--ht-text-muted);
  font-variant-numeric: tabular-nums;
}
.ag-dot {
  flex: none;
  width: 9px;
  height: 9px;
  border-radius: 50%;
}
.ag-line {
  flex: none;
  width: 18px;
  height: 0;
  border-top: 2px solid var(--ht-graph-edge);
}
.ag-line--mentions {
  border-top-style: dashed;
}
.ag-line--uses {
  border-top-color: var(--el-color-primary);
  border-top-width: 3px;
}
.ag-switch {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-height: 30px;
  font-size: var(--ht-font-size-sm);
  color: var(--ht-text-regular);
}
.ag-issue-row {
  display: flex;
  align-items: center;
  gap: var(--ht-space-2);
  width: 100%;
  padding: 5px var(--ht-space-2);
  border: 0;
  border-radius: var(--ht-radius-md);
  background: transparent;
  color: var(--ht-text-regular);
  font-size: var(--ht-font-size-sm);
  text-align: left;
  cursor: pointer;
}
.ag-issue-row:hover {
  background: var(--ht-aside-bg-hover);
}
.ag-issue-row__label {
  flex: 1;
}
.ag-empty-tip {
  font-size: var(--ht-font-size-sm);
  color: var(--ht-text-muted);
}
.ag-stage {
  position: relative;
  flex: 1;
  min-width: 0;
  background-color: var(--ht-graph-canvas);
  background-image: radial-gradient(var(--ht-graph-grid) 1px, transparent 1px);
  background-size: 22px 22px;
}
.ag-canvas {
  position: absolute;
  inset: 0 0 32px 0;
}
.ag-overlay {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--ht-space-2);
  color: var(--ht-text-muted);
  font-size: var(--ht-font-size-sm);
  pointer-events: none;
}
.ag-overlay :deep(.el-button) {
  pointer-events: auto;
}
.ag-topleft {
  position: absolute;
  top: var(--ht-space-3);
  left: calc(var(--ht-space-3) + var(--ag-toggle-overhang));
  right: var(--ht-space-3);
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--ht-space-2);
  pointer-events: none;
}
.ag-topleft > * {
  pointer-events: auto;
}
.ag-hint {
  display: flex;
  align-items: center;
  gap: var(--ht-space-2);
  padding: 4px 6px 4px 14px;
  border: 1px solid var(--ht-card-border);
  border-radius: var(--ht-radius-pill);
  background: var(--ht-card-bg);
  box-shadow: var(--ht-shadow-md);
  font-size: var(--ht-font-size-sm);
  color: var(--ht-text-regular);
}
.ag-stats {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  display: flex;
  align-items: center;
  gap: var(--ht-space-5);
  height: 32px;
  padding: 0 var(--ht-space-4);
  border-top: 1px solid var(--ht-card-border);
  background: var(--ht-card-bg);
  font-size: var(--ht-font-size-xs);
  color: var(--ht-text-muted);
}
.ag-stats b {
  color: var(--ht-text-strong);
  font-variant-numeric: tabular-nums;
}
.ag-stats > span {
  white-space: nowrap;
}
.ag-stats__tip {
  min-width: 0;
  margin-left: auto;
  overflow: hidden;
  text-overflow: ellipsis;
}
</style>

<style>
/* G6 tooltip 挂在画布容器外层，scoped 样式够不着 */
.g6-tooltip {
  padding: 0 !important;
  border: 1px solid var(--ht-card-border) !important;
  border-radius: var(--ht-radius-lg) !important;
  background: var(--ht-card-bg) !important;
  box-shadow: var(--ht-shadow-md) !important;
}
.ag-tip {
  padding: 8px 12px;
  max-width: 260px;
  font-size: 12px;
  color: var(--ht-text-regular);
}
.ag-tip__kind {
  color: var(--ht-text-muted);
}
.ag-tip__name {
  font-size: 13px;
  font-weight: 600;
  color: var(--ht-text-strong);
  word-break: break-all;
}
.ag-tip__meta {
  margin-top: 2px;
}
.ag-tip__issue {
  margin-top: 4px;
  color: var(--ht-graph-issue-error);
}
</style>
