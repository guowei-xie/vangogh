<template>
  <aside class="ag-panel">
    <header class="ag-panel__head">
      <span class="ag-panel__badge" :style="{ background: color }">{{ meta.glyph }}</span>
      <div class="ag-panel__title">
        <div class="ag-panel__kind">{{ meta.label }}</div>
        <div class="ag-panel__name" :title="node.label">{{ node.label }}</div>
        <div v-if="showKey" class="ag-panel__code">{{ node.key }}</div>
      </div>
      <el-button text circle :icon="Close" aria-label="关闭" @click="$emit('close')" />
    </header>

    <div class="ag-panel__chips">
      <span class="ag-chip" :class="`ag-chip--${statusTone}`">{{ statusText }}</span>
      <span v-if="node.global" class="ag-chip ag-chip--primary">全局注入</span>
      <span v-if="node.sensitivity" class="ag-chip" :class="node.sensitivity === 'sensitive' ? 'ag-chip--danger' : ''">
        {{ SENSITIVITY[node.sensitivity] ?? node.sensitivity }}
      </span>
      <span v-if="node.other_role_count" class="ag-chip">另被 {{ node.other_role_count }} 个角色共用</span>
    </div>

    <div class="ag-panel__actions">
      <el-button size="small" type="primary" plain :icon="Aim" @click="$emit('impact')">
        {{ impactActive ? '退出影响面' : '查看影响面' }}
      </el-button>
      <el-button v-if="detailLink" size="small" :icon="TopRight" @click="router.push(detailLink)">
        去详情
      </el-button>
    </div>

    <el-tabs v-model="tab" class="ag-panel__tabs">
      <el-tab-pane label="概览" name="overview">
        <dl class="ag-kv">
          <template v-for="row in overviewRows" :key="row.k">
            <dt>{{ row.k }}</dt>
            <dd>{{ row.v }}</dd>
          </template>
        </dl>
        <p v-if="node.description" class="ag-desc">{{ node.description }}</p>
        <div v-if="previewLoading" class="ag-muted">加载内容预览…</div>
        <template v-else-if="preview">
          <div class="ag-section-title">{{ preview.title }}</div>
          <SqlView v-if="preview.sql" :sql="preview.sql" class="ag-preview" />
          <MarkdownView v-else :value="preview.md" class="ag-preview ag-preview--md" />
        </template>
      </el-tab-pane>

      <el-tab-pane :label="`关系 ${neighbors.length}`" name="relations">
        <div v-if="!neighbors.length" class="ag-muted">当前筛选下没有相连节点</div>
        <div v-for="g in neighborGroups" :key="g.title" class="ag-rel-group">
          <div class="ag-section-title">{{ g.title }} · {{ g.items.length }}</div>
          <button
            v-for="it in g.items"
            :key="it.node.id + it.edge.id"
            class="ag-rel"
            type="button"
            @click="$emit('focus', it.node.id)"
          >
            <span class="ag-dot" :style="{ background: colors.kind[it.node.kind] }" />
            <span class="ag-rel__name">{{ it.node.label }}</span>
            <span class="ag-rel__meta">{{ edgeNote(it.edge) }}</span>
          </button>
        </div>
      </el-tab-pane>

      <el-tab-pane :label="`问题 ${issues.length}`" name="issues">
        <div v-if="!issues.length" class="ag-muted">没有发现治理问题</div>
        <div v-for="(it, i) in issues" :key="i" class="ag-issue" :class="`ag-issue--${it.severity}`">
          <div class="ag-issue__label">{{ ISSUE_META[it.code]?.label ?? it.code }}</div>
          <div class="ag-issue__msg">
            <template v-if="it.code === 'stale'">{{ staleLabel(it.reason) }}：</template>{{ it.message }}
          </div>
          <div v-if="it.refs?.length" class="ag-issue__refs">
            <code v-for="r in it.refs" :key="r">{{ r }}</code>
          </div>
        </div>
      </el-tab-pane>
    </el-tabs>
  </aside>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Aim, Close, TopRight } from '@element-plus/icons-vue'
import { formatDateTime } from '../../utils/format'
import { staleLabel } from '../../utils/enums'
import SqlView from '../../components/SqlView.vue'
import MarkdownView from '../../components/MarkdownView.vue'
import type { GraphEdge, GraphIssue, GraphNode, NodeKind } from '../../api/assetGraph'
import {
  metricsApi,
  methodsApi,
  sqlTemplatesApi,
  systemPromptsApi,
  workflowsApi,
} from '../../api/content'
import { useAuthStore } from '../../stores/auth'
import { ISSUE_META, KIND_META, edgeNote, graphColors } from './graphTheme'

const props = defineProps<{
  node: GraphNode
  /** 当前可见图里与它直接相连的节点 */
  neighbors: { node: GraphNode; edge: GraphEdge }[]
  issues: GraphIssue[]
  impactActive: boolean
}>()
defineEmits<{ close: []; impact: []; focus: [id: string] }>()

const router = useRouter()
const auth = useAuthStore()
const tab = ref('overview')
const colors = computed(() => graphColors())
const meta = computed(() => KIND_META[props.node.kind])
const color = computed(() => colors.value.kind[props.node.kind])
// 用户节点的 key 是 token id，对运营没有意义
const showKey = computed(() => props.node.kind !== 'user' && props.node.key !== props.node.label)

const SENSITIVITY: Record<string, string> = { public: '公开', internal: '内部', sensitive: '敏感' }
const STATUS: Record<string, [string, string]> = {
  active: ['在用', 'success'],
  archived: ['已归档', 'muted'],
  deleted: ['已删除', 'danger'],
  missing: ['配置缺失', 'danger'],
  disabled: ['已停用', 'muted'],
  draft: ['草稿', 'muted'],
}
const statusText = computed(() => STATUS[props.node.status]?.[0] ?? props.node.status)
const statusTone = computed(() => STATUS[props.node.status]?.[1] ?? 'muted')


const overviewRows = computed(() => {
  const n = props.node
  const m = n.metrics
  const rows: { k: string; v: string | number }[] = []
  const push = (k: string, v: unknown) => {
    if (v !== undefined && v !== null && v !== '') rows.push({ k, v: v as string | number })
  }
  switch (n.kind) {
    case 'user':
      push('窗口调用', m.calls ?? 0)
      push('最近使用', formatDateTime(n.last_used_at))
      break
    case 'role_pack':
      push('当前版本', n.current_version ?? '未发布')
      push('授权人数', m.grant_count ?? 0)
      push('活跃人数', m.active_users ?? 0)
      push('窗口调用', m.calls ?? 0)
      break
    case 'table':
      push('数据源', n.source_code ?? '本地库')
      push('schema', n.schema)
      push('列数', n.column_count)
      push('引用角色包', m.ref_count ?? 0)
      push('窗口查询', m.calls ?? 0)
      break
    case 'data_app':
      push('窗口调用', m.calls ?? 0)
      break
    case 'data_source':
      push('类型', n.local ? '本地 DuckDB' : '远程 SQL-over-HTTP')
      break
    default:
      push('引用角色包', m.ref_count ?? 0)
      if (m.calls !== undefined) push('窗口调用', m.calls)
      push('最近更新', formatDateTime(n.updated_at))
  }
  return rows
})

// ---- 关系分组：按对端类型
const neighborGroups = computed(() => {
  const groups = new Map<NodeKind, typeof props.neighbors>()
  for (const it of props.neighbors) {
    const list = groups.get(it.node.kind) ?? []
    list.push(it)
    groups.set(it.node.kind, list)
  }
  return [...groups.entries()].map(([kind, items]) => ({
    title: KIND_META[kind].label,
    items: [...items].sort((a, b) => (b.edge.calls ?? 0) - (a.edge.calls ?? 0)),
  }))
})

// ---- 去详情：已有页面的深链
const detailLink = computed(() => {
  const n = props.node
  const assetPath: Partial<Record<NodeKind, string>> = {
    metric: '/content/metrics',
    method: '/content/methods',
    sql_template: '/content/sql-templates',
    system_prompt: '/content/system-prompts',
    workflow: '/content/workflows',
  }
  if (n.status === 'deleted' || n.status === 'missing') return null
  if (assetPath[n.kind] && n.db_id && auth.hasPerm('content_assets.read')) {
    return { path: assetPath[n.kind]!, query: { open: String(n.db_id) } }
  }
  if (n.kind === 'role_pack' && auth.hasPerm('role_packs.read')) return `/role-packs/${n.key}`
  if (n.kind === 'table' && auth.hasPerm('tables.read')) return `/tables/${encodeURIComponent(n.key)}`
  if (n.kind === 'user' && auth.hasPerm('tokens.read')) return `/tokens/${n.key}`
  if (n.kind === 'data_app' && n.db_id && auth.hasPerm('data_apps.read')) return `/data-apps/${n.db_id}`
  if (n.kind === 'data_source' && !n.local && auth.hasPerm('data_sources.read')) {
    return `/data-sources/${n.key}`
  }
  return null
})

// ---- 内容预览（有 content_assets.read 才拉）
interface Preview {
  title: string
  sql?: string
  md?: string
}
const preview = ref<Preview | null>(null)
const previewLoading = ref(false)
let seq = 0

watch(
  () => props.node.id,
  async () => {
    tab.value = 'overview'
    preview.value = null
    previewLoading.value = false
    // 先递增再判断：切到无预览的节点也要作废上一个节点仍在途的请求
    const my = ++seq
    const n = props.node
    const id = n.db_id
    if (!id || n.status === 'deleted' || !auth.hasPerm('content_assets.read')) return
    previewLoading.value = true
    try {
      let p: Preview | null = null
      if (n.kind === 'metric') {
        const d = await metricsApi.get(id)
        p = { title: `口径${d.unit ? `（${d.unit}）` : ''}`, md: d.definition }
      } else if (n.kind === 'sql_template') {
        p = { title: 'SQL', sql: (await sqlTemplatesApi.get(id)).sql }
      } else if (n.kind === 'method') {
        p = { title: '方法说明', md: (await methodsApi.get(id)).description }
      } else if (n.kind === 'workflow') {
        p = { title: '工作流正文', md: (await workflowsApi.get(id)).workflow_md }
      } else if (n.kind === 'system_prompt') {
        p = { title: '提示词', md: (await systemPromptsApi.get(id)).content }
      }
      if (my === seq) preview.value = p
    } catch {
      // 预览是锦上添花：拉不到就只展示图上已有的信息
    } finally {
      if (my === seq) previewLoading.value = false
    }
  },
  { immediate: true },
)
</script>

<style scoped>
.ag-panel {
  display: flex;
  flex-direction: column;
  width: 360px;
  max-width: 100%;
  height: 100%;
  min-height: 0;
  background: var(--ht-card-bg);
  border-left: 1px solid var(--ht-card-border);
  overflow: hidden;
}
.ag-panel__head {
  display: flex;
  align-items: flex-start;
  gap: var(--ht-space-3);
  padding: var(--ht-space-4) var(--ht-space-4) var(--ht-space-2);
}
.ag-panel__badge {
  flex: none;
  display: grid;
  place-items: center;
  width: 36px;
  height: 36px;
  border-radius: var(--ht-radius-lg);
  color: #fff;
  font-weight: 600;
}
.ag-panel__title {
  flex: 1;
  min-width: 0;
}
.ag-panel__kind {
  font-size: var(--ht-font-size-xs);
  color: var(--ht-text-muted);
}
.ag-panel__name {
  font-size: var(--ht-font-size-lg);
  font-weight: 600;
  color: var(--ht-text-strong);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ag-panel__code {
  font-family: var(--ht-font-mono);
  font-size: var(--ht-font-size-xs);
  color: var(--ht-text-muted);
  word-break: break-all;
}
.ag-panel__chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 0 var(--ht-space-4);
}
.ag-chip {
  padding: 1px 8px;
  border-radius: var(--ht-radius-pill);
  font-size: var(--ht-font-size-xs);
  background: var(--ht-status-draft-bg);
  color: var(--ht-status-draft);
}
.ag-chip--success {
  background: var(--ht-status-active-bg);
  color: var(--ht-status-active);
}
.ag-chip--danger {
  background: var(--ht-status-rejected-bg);
  color: var(--ht-status-rejected);
}
.ag-chip--primary {
  background: var(--ht-status-primary-bg);
  color: var(--ht-status-primary);
}
.ag-panel__actions {
  display: flex;
  gap: var(--ht-space-2);
  padding: var(--ht-space-3) var(--ht-space-4) 0;
}
.ag-panel__tabs {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  padding: 0 var(--ht-space-4);
}
.ag-panel__tabs :deep(.el-tabs__content) {
  flex: 1;
  overflow: auto;
  padding-bottom: var(--ht-space-4);
}
.ag-kv {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 6px var(--ht-space-4);
  margin: 0;
  font-size: var(--ht-font-size-sm);
}
.ag-kv dt {
  color: var(--ht-text-muted);
}
.ag-kv dd {
  margin: 0;
  color: var(--ht-text-strong);
  word-break: break-all;
}
.ag-desc {
  margin: var(--ht-space-3) 0 0;
  font-size: var(--ht-font-size-sm);
  color: var(--ht-text-regular);
  line-height: 1.6;
}
.ag-section-title {
  margin: var(--ht-space-4) 0 var(--ht-space-2);
  font-size: var(--ht-font-size-xs);
  font-weight: 600;
  color: var(--ht-text-muted);
  letter-spacing: 0.02em;
}
.ag-preview {
  max-height: 320px;
  overflow: auto;
  border-radius: var(--ht-radius-md);
}
.ag-preview--md {
  padding: var(--ht-space-3);
  border: 1px solid var(--ht-card-border);
  font-size: var(--ht-font-size-sm);
}
.ag-muted {
  padding: var(--ht-space-3) 0;
  font-size: var(--ht-font-size-sm);
  color: var(--ht-text-muted);
}
.ag-rel-group + .ag-rel-group {
  margin-top: var(--ht-space-2);
}
.ag-rel {
  display: flex;
  align-items: center;
  gap: var(--ht-space-2);
  width: 100%;
  padding: 6px var(--ht-space-2);
  border: 0;
  border-radius: var(--ht-radius-md);
  background: transparent;
  color: var(--ht-text-regular);
  font-size: var(--ht-font-size-sm);
  text-align: left;
  cursor: pointer;
}
.ag-rel:hover {
  background: var(--ht-aside-bg-hover);
}
.ag-dot {
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 50%;
}
.ag-rel__name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ag-rel__meta {
  flex: none;
  font-size: var(--ht-font-size-xs);
  color: var(--ht-text-muted);
}
.ag-issue {
  padding: var(--ht-space-2) var(--ht-space-3);
  margin-bottom: var(--ht-space-2);
  border-left: 3px solid var(--ht-graph-issue-info);
  border-radius: var(--ht-radius-sm);
  background: var(--ht-page-bg);
}
.ag-issue--error {
  border-left-color: var(--ht-graph-issue-error);
}
.ag-issue--warn {
  border-left-color: var(--ht-graph-issue-warn);
}
.ag-issue__label {
  font-size: var(--ht-font-size-sm);
  font-weight: 600;
  color: var(--ht-text-strong);
}
.ag-issue__msg {
  font-size: var(--ht-font-size-sm);
  color: var(--ht-text-regular);
}
.ag-issue__refs {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 4px;
}
.ag-issue__refs code {
  font-size: var(--ht-font-size-xs);
  padding: 0 4px;
  border-radius: var(--ht-radius-sm);
  background: var(--ht-code-bg);
}
</style>
