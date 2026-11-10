<template>
  <div v-click-outside="close" class="ag-scope">
    <div class="ag-scope__head">
      <el-tooltip :disabled="mode === 'none'" content="回到整个范围" placement="bottom">
        <button
          type="button"
          class="ag-scope__crumb"
          :class="{ 'is-link': mode !== 'none' }"
          @click="mode !== 'none' && $emit('clear')"
        >
          {{ scopeLabel }} · 可见 {{ visibleIds.size }} 个节点
        </button>
      </el-tooltip>
      <template v-if="mode !== 'none' && target">
        <span class="ag-scope__sep">›</span>
        <span class="ag-scope__mode" :title="modeText">
          {{ modeText }}
        </span>
        <el-button v-if="mode === 'impact'" text size="small" @click="$emit('exitImpact')">退出</el-button>
      </template>
    </div>

    <div class="ag-scope__kinds">
      <button
        v-for="g in groups"
        :key="g.kind"
        type="button"
        class="ag-scope__kind"
        :class="{ 'is-empty': !g.nodes.length, 'is-open': openKind === g.kind }"
        :disabled="!g.nodes.length"
        :aria-expanded="openKind === g.kind"
        @click="toggle(g.kind)"
      >
        <span class="ag-dot" :style="{ background: colors.kind[g.kind] }" />
        {{ KIND_META[g.kind].label }}
        <b>{{ countText(g) }}</b>
        <span v-if="g.hidden" class="ag-scope__muted">（隐藏 {{ g.hidden }}）</span>
        <el-icon v-if="g.nodes.length" class="ag-scope__caret">
          <component :is="openKind === g.kind ? ArrowUp : ArrowDown" />
        </el-icon>
      </button>
    </div>

    <!-- 名单在卡片内向下展开：不会盖住换行后的类型按钮，切换类型一下就到 -->
    <div v-if="openGroup" class="ag-list">
      <div class="ag-list__title">
        <span>{{ KIND_META[openGroup.kind].label }} · {{ countText(openGroup) }}</span>
        <el-button text circle size="small" :icon="Close" aria-label="收起名单" @click="close" />
      </div>
      <el-input
        v-if="openGroup.nodes.length > FILTER_MIN"
        v-model="query"
        size="small"
        clearable
        placeholder="过滤名称"
        class="ag-list__filter"
      />
      <div class="ag-list__list">
        <template v-for="(sec, i) in openSections" :key="i">
          <div v-if="sec.title && sec.items.length" class="ag-list__sec">{{ sec.title }}</div>
          <button
            v-for="{ node: n, sev } in sec.items"
            :key="n.id"
            type="button"
            class="ag-list__item"
            :class="{ 'is-selected': n.id === target?.id }"
            :disabled="sec.disabled"
            @click="$emit('pick', n.id)"
          >
            <span class="ag-dot" :style="{ background: colors.kind[n.kind] }" />
            <span class="ag-list__name" :title="n.label">{{ n.label }}</span>
            <SeverityMark :sev="sev" />
            <span v-if="n.id === target?.id" class="ag-scope__muted">当前选中</span>
          </button>
        </template>
        <div v-if="openSections.every((s) => !s.items.length)" class="ag-list__empty">没有匹配的名称</div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { ClickOutside as vClickOutside } from 'element-plus'
import { ArrowDown, ArrowUp, Close } from '@element-plus/icons-vue'
import type { GraphNode, NodeKind, Severity } from '../../api/assetGraph'
import { KIND_META, KIND_ORDER, graphColors, worstSeverity } from './graphTheme'
import SeverityMark from './SeverityMark.vue'

export type ScopeMode = 'none' | 'focus' | 'impact'

const props = defineProps<{
  mode: ScopeMode
  /** 第一层范围的名称（角色包筛选等） */
  scopeLabel: string
  /** 名单的全集：无聚焦 / 聚焦时是可见节点，影响面时是整图上的影响集合（不含起点） */
  nodes: GraphNode[]
  /** 聚焦时的高亮邻域（含选中节点本身）；非聚焦为 null */
  linked: ReadonlySet<string> | null
  /** 画布上画出来的节点；影响面里不在其中的算「被筛选隐藏」 */
  visibleIds: Map<string, GraphNode>
  /** 聚焦 / 影响面的起点，即当前选中节点 */
  target: GraphNode | null
  hops: number
  /** 即使波及 0 个也要显示的类型（影响面的关键类型：没有 ≠ 没算；调用方只传整图里存在的） */
  pinnedKinds: readonly NodeKind[]
}>()
defineEmits<{ pick: [id: string]; clear: []; exitImpact: [] }>()

const FILTER_MIN = 15
const colors = computed(() => graphColors())
const query = ref('')
const openKind = ref<NodeKind | null>(null)

const collator = new Intl.Collator('zh-CN')

const close = () => (openKind.value = null)

function toggle(kind: NodeKind) {
  openKind.value = openKind.value === kind ? null : kind
  query.value = ''
}

const count = (nodes: GraphNode[], pred: (n: GraphNode) => boolean) =>
  nodes.reduce((c, n) => c + (pred(n) ? 1 : 0), 0)

// 分组排序只随名单全集变化；选中 / 跳数变化只重算下面的计数
const byKind = computed(() => {
  const m = new Map<NodeKind, GraphNode[]>()
  for (const n of props.nodes) (m.get(n.kind) ?? m.set(n.kind, []).get(n.kind)!).push(n)
  for (const list of m.values()) list.sort((a, b) => collator.compare(a.label, b.label))
  return m
})

interface Group {
  kind: NodeKind
  nodes: GraphNode[]
  linked: number
  hidden: number
}

const groups = computed<Group[]>(() =>
  KIND_ORDER.filter((k) => byKind.value.has(k) || props.pinnedKinds.includes(k)).map((kind) => {
    const nodes = byKind.value.get(kind) ?? []
    const linked = props.linked
    const self = props.target?.id
    return {
      kind,
      nodes,
      linked: linked ? count(nodes, (n) => n.id !== self && linked.has(n.id)) : 0,
      hidden: props.mode === 'impact' ? count(nodes, (n) => !props.visibleIds.has(n.id)) : 0,
    }
  }),
)
const modeText = computed(() => {
  const label = props.target?.label ?? ''
  return props.mode === 'impact' ? `影响面：${label}` : `聚焦 ${label}（${props.hops} 跳）`
})
const countText = (g: Group) => (props.mode === 'focus' ? `${g.linked} 相连 / ${g.nodes.length}` : `${g.nodes.length}`)

interface Section {
  title: string
  items: { node: GraphNode; sev: Severity | null }[]
  disabled?: boolean
}

// 打开的类型在范围变化后可能不在了（如取消勾选），名单随之收起
const openGroup = computed(() => groups.value.find((g) => g.kind === openKind.value && g.nodes.length) ?? null)

const openSections = computed<Section[]>(() => {
  const g = openGroup.value
  if (!g) return []
  const q = query.value.trim().toLowerCase()
  const nodes = q
    ? g.nodes.filter((n) => n.label.toLowerCase().includes(q) || n.key.toLowerCase().includes(q))
    : g.nodes
  const sec = (title: string, list: GraphNode[], disabled = false): Section => ({
    title,
    items: list.map((node) => ({ node, sev: worstSeverity(node.issues) })),
    disabled,
  })
  if (props.mode === 'focus' && props.linked) {
    const linked = props.linked
    const self: GraphNode[] = []
    const near: GraphNode[] = []
    const rest: GraphNode[] = []
    for (const n of nodes) (n.id === props.target?.id ? self : linked.has(n.id) ? near : rest).push(n)
    const nearTitle = props.hops > 1 ? `${props.hops} 跳内相连` : '直接相连'
    return [sec('', self), sec(`${nearTitle}（${near.length}）`, near), sec(`范围内其余（${rest.length}）`, rest)]
  }
  if (props.mode === 'impact') {
    const shown: GraphNode[] = []
    const hidden: GraphNode[] = []
    for (const n of nodes) (props.visibleIds.has(n.id) ? shown : hidden).push(n)
    return [sec('', shown), sec(`已被筛选隐藏（${hidden.length}）`, hidden, true)]
  }
  return [sec('', nodes)]
})
</script>

<style scoped>
.ag-scope {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-width: min(100%, 560px);
  padding: 8px 10px;
  border: 1px solid var(--ht-card-border);
  border-radius: var(--ht-radius-lg);
  background: var(--ht-card-bg);
  box-shadow: var(--ht-shadow-md);
  font-size: var(--ht-font-size-sm);
  color: var(--ht-text-regular);
}
.ag-scope__head {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.ag-scope__crumb {
  flex: none;
  padding: 0;
  border: 0;
  background: none;
  font: inherit;
  font-weight: 600;
  color: var(--ht-text-strong);
  cursor: default;
}
.ag-scope__crumb.is-link {
  color: var(--el-color-primary);
  cursor: pointer;
}
.ag-scope__crumb.is-link:hover {
  text-decoration: underline;
}
.ag-scope__sep {
  color: var(--ht-text-muted);
}
.ag-scope__mode {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 600;
  color: var(--ht-text-strong);
}
.ag-scope__kinds {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.ag-scope__kind {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 24px;
  padding: 0 6px 0 8px;
  border: 1px solid var(--ht-card-border);
  border-radius: var(--ht-radius-pill);
  background: transparent;
  font: inherit;
  font-size: var(--ht-font-size-xs);
  color: var(--ht-text-regular);
  cursor: pointer;
}
.ag-scope__kind:hover {
  background: var(--ht-aside-bg-hover);
}
.ag-scope__kind.is-open {
  border-color: var(--el-color-primary-light-5);
  background: var(--el-color-primary-light-9);
}
.ag-scope__kind.is-empty {
  border-style: dashed;
  color: var(--ht-text-muted);
  cursor: default;
}
.ag-scope__kind.is-empty:hover {
  background: transparent;
}
.ag-scope__kind b {
  color: var(--ht-text-strong);
  font-variant-numeric: tabular-nums;
}
.ag-scope__caret {
  font-size: 10px;
  color: var(--ht-text-muted);
}
.ag-scope__muted {
  font-size: var(--ht-font-size-xs);
  color: var(--ht-text-muted);
  white-space: nowrap;
}
.ag-dot {
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 50%;
}
.ag-list {
  margin: 2px -4px -2px;
  padding-top: 6px;
  border-top: 1px solid var(--ht-card-border);
}
.ag-list__title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 4px 4px 8px;
  font-size: var(--ht-font-size-xs);
  font-weight: 600;
  color: var(--ht-text-strong);
}
.ag-list__filter {
  padding: 0 4px 6px;
}
.ag-list__list {
  max-height: 320px;
  overflow-y: auto;
}
.ag-list__sec {
  padding: 6px 8px 2px;
  font-size: var(--ht-font-size-xs);
  color: var(--ht-text-muted);
}
.ag-list__item {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  padding: 4px 8px;
  border: 0;
  border-radius: var(--ht-radius-md);
  background: transparent;
  font: inherit;
  color: var(--ht-text-regular);
  text-align: left;
  cursor: pointer;
}
.ag-list__item:hover:not(:disabled) {
  background: var(--ht-aside-bg-hover);
}
.ag-list__item.is-selected {
  color: var(--el-color-primary);
  font-weight: 600;
}
.ag-list__item:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.ag-list__name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ag-list__empty {
  padding: 6px 8px;
  font-size: var(--ht-font-size-xs);
  color: var(--ht-text-muted);
}
</style>
