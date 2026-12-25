<template>
  <el-tabs v-model="view" class="audit-tabs">
    <!-- 明细与概览是同一批行的两种看法。概览这一半是从分析看板搬过来的：
         运营自己做了什么属于审计，不是用量分析。 -->
    <el-tab-pane label="调用明细" name="detail" />
    <el-tab-pane label="运营动作概览" name="ops" />
  </el-tabs>

  <OpsSummaryView v-if="view === 'ops'" />

  <template v-else>
    <el-form inline class="audit-form" @submit.prevent="onSearch">
      <el-form-item label="角色 code">
        <el-input v-model="form.role_code" placeholder="如 ecom-ops-analyst" style="width: 170px" clearable />
      </el-form-item>
      <el-form-item label="工具">
        <el-input v-model="form.tool" placeholder="如 run_query" style="width: 150px" clearable />
      </el-form-item>
      <el-form-item label="表">
        <el-input v-model="form.table" style="width: 160px" clearable />
      </el-form-item>
      <el-form-item label="结果">
        <el-select v-model="form.ok" placeholder="全部" style="width: 100px">
          <el-option label="全部" value="" />
          <el-option label="成功" value="true" />
          <el-option label="失败" value="false" />
        </el-select>
      </el-form-item>
      <el-form-item label="来源">
        <el-select v-model="form.source" placeholder="全部" style="width: 110px">
          <el-option v-for="o in SOURCE_OPTIONS" :key="o.value" :label="o.label" :value="o.value" />
        </el-select>
      </el-form-item>
      <el-form-item>
        <el-checkbox v-model="form.slow">只看慢调用（&gt;5s）</el-checkbox>
      </el-form-item>
      <el-form-item label="时间范围">
        <el-date-picker
          v-model="form.range"
          type="datetimerange"
          range-separator="至"
          start-placeholder="开始"
          end-placeholder="结束"
          value-format="YYYY-MM-DDTHH:mm:ss"
        />
      </el-form-item>
      <el-form-item label="token_hash">
        <el-input v-model="form.token_hash" style="width: 200px" clearable />
      </el-form-item>
      <el-form-item>
        <el-button type="primary" :loading="loading" native-type="submit">查询</el-button>
      </el-form-item>
    </el-form>

    <!-- 当前生效的筛选。从看板下钻过来时，运营一眼就能确认「看的是谁、哪段时间」 -->
    <div v-if="activeTags.length" class="filter-tags">
      <span class="text-muted">当前筛选：</span>
      <el-tag
        v-for="t in activeTags"
        :key="t.key"
        closable
        effect="plain"
        @close="removeFilter(t.key)"
      >
        {{ t.label }}
      </el-tag>
    </div>

    <el-card v-if="applied.from && applied.to" shadow="never" class="digest-card" v-loading="digestLoading">
      <template v-if="digest">
        <div class="digest-head">
          <span>{{ digestLine }}</span>
          <span v-if="digest.first_ts" class="text-muted">
            {{ formatDateTime(digest.first_ts) }} ~ {{ formatDateTime(digest.last_ts) }}
          </span>
        </div>
        <div class="digest-grid">
          <div v-for="g in digestGroups" :key="g.title" class="digest-group">
            <div class="digest-title">{{ g.title }}</div>
            <div v-if="!g.items.length" class="text-muted">—</div>
            <div v-for="b in g.items" :key="b.key" class="digest-item">
              <a v-if="g.pick" class="drill-link digest-key" :title="`按「${b.key}」筛选`" @click="g.pick(b.key)">
                {{ b.key }}
              </a>
              <span v-else class="digest-key">{{ b.key }}</span>
              <span class="text-muted">{{ b.calls }}</span>
            </div>
          </div>
        </div>
        <div v-if="digest.tables_sampled" class="text-muted digest-note">
          「常用表」只统计了最近 5000 次调用。
        </div>
      </template>
    </el-card>

    <div class="table-head">
      <span class="text-muted">共 {{ total }} 条，按时间倒序；点行首箭头展开看 SQL 和参数</span>
      <el-button link size="small" :disabled="!rows.length" @click="onExport">导出本页 CSV</el-button>
    </div>

    <el-table :data="rows" v-loading="loading" border row-key="id">
      <el-table-column type="expand">
        <template #default="{ row }">
          <div class="expand-body">
            <template v-if="sqlOf(row)">
              <div class="expand-title">
                SQL{{ row.details?.sql_truncated ? '（超过 4KB，已截断）' : '' }}
                <el-button link size="small" @click="copy(sqlOf(row))">复制</el-button>
              </div>
              <SqlView :sql="sqlOf(row)" class="sql-scroll" />
            </template>
            <div v-else-if="QUERY_TOOLS.has(row.tool)" class="text-muted">该记录未保存 SQL 原文（默认不记录，可在 [audit] 段把 log_sql 设为 true 开启）。</div>
            <template v-if="row.details?.template_code">
              <div class="expand-title">模板</div>
              <code class="code-inline">{{ row.details.template_code }}</code>
            </template>
            <template v-if="row.details?.params && Object.keys(row.details.params).length">
              <div class="expand-title">模板参数</div>
              <pre class="json-block">{{ JSON.stringify(row.details.params, null, 2) }}</pre>
            </template>
            <template v-if="otherDetails(row)">
              <div class="expand-title">其他信息</div>
              <pre class="json-block">{{ otherDetails(row) }}</pre>
            </template>
          </div>
        </template>
      </el-table-column>
      <el-table-column label="时间" width="160">
        <template #default="{ row }">{{ formatDateTime(row.ts) }}</template>
      </el-table-column>
      <el-table-column prop="tool" label="工具" width="150" />
      <el-table-column label="结果" width="160">
        <template #default="{ row }">
          <el-tag v-if="row.ok" type="success" size="small">成功</el-tag>
          <el-tag v-else type="danger" size="small">{{ row.err_code || '失败' }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="提交者" min-width="130">
        <template #default="{ row }">
          <el-tooltip
            v-if="row.submitter_source === 'client' && row.token_hash"
            :content="`token_hash: ${row.token_hash}`"
            placement="top"
          >
            <span>
              <el-tag size="small" type="info" effect="plain">客户端</el-tag>
              <span class="ml-6">{{ row.submitter_label }}</span>
            </span>
          </el-tooltip>
          <span v-else-if="row.submitter_source === 'data_app'">
            <el-tag size="small" type="success" effect="plain">应用</el-tag>
            <span class="ml-6">{{ row.submitter_label }}</span>
          </span>
          <span v-else-if="row.submitter_source === 'admin'">
            <el-tag size="small" type="warning" effect="plain">运营</el-tag>
            <span class="ml-6">{{ row.submitter_label }}</span>
          </span>
          <span v-else class="text-muted">-</span>
        </template>
      </el-table-column>
      <el-table-column label="角色包" min-width="150" show-overflow-tooltip>
        <template #default="{ row }">
          <span v-if="row.role_pack_code" :title="row.role_pack_name || ''">
            <span class="mono">{{ row.role_pack_code }}</span>
          </span>
          <span v-else-if="row.role_pack_id">#{{ row.role_pack_id }}</span>
          <span v-else class="text-muted">-</span>
        </template>
      </el-table-column>
      <el-table-column label="内容" min-width="260">
        <template #default="{ row }">
          <div v-if="row.details?.template_code" class="mono sql-preview">
            模板：{{ row.details.template_code }}
          </div>
          <div v-if="sqlOf(row)" class="mono sql-preview" :title="sqlOf(row)">{{ sqlOf(row) }}</div>
          <el-tag v-for="t in row.tables ?? []" :key="t" size="small" class="table-tag">{{ t }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="耗时" width="90" align="right">
        <template #default="{ row }">
          <span :class="{ 'warn-text': (row.latency_ms ?? 0) > SLOW_MS }">{{ formatMs(row.latency_ms) }}</span>
        </template>
      </el-table-column>
      <el-table-column prop="rows_returned" label="行数" width="80" align="right" />
    </el-table>

    <el-pagination
      class="pager"
      layout="total, sizes, prev, pager, next"
      :total="total"
      :page-sizes="[20, 50, 100, 200]"
      :page-size="applied.size"
      :current-page="applied.page"
      @current-change="onPage"
      @size-change="onSize"
    />
  </template>
</template>

<script setup lang="ts">
import dayjs from 'dayjs'
import { ElMessage } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'
import { useRoute, useRouter, type LocationQuery } from 'vue-router'

import {
  auditApi,
  type AuditDigest,
  type AuditFilterQuery,
  type AuditLogItem,
  type DigestBucket,
} from '../../api/audit'
import SqlView from '../../components/SqlView.vue'
import { exportCsv } from '../../composables/useListView'
import { copyText } from '../../utils/clipboard'
import { formatDateTime, formatMs, formatNum } from '../../utils/format'
import OpsSummaryView from './OpsSummaryView.vue'

const SLOW_MS = 5000 // 与后端 metrics.SLOW_CALL_MS 一致
const FMT = 'YYYY-MM-DDTHH:mm:ss'
const QUERY_TOOLS = new Set(['run_query', 'run_template_sql', 'api.query', 'api.run_template', 'admin.data_app.dry_run'])

const SOURCE_OPTIONS = [
  { label: '全部', value: '' },
  { label: '客户端', value: 'client' },
  { label: '应用', value: 'data_app' },
  { label: '运营', value: 'admin' },
  { label: '未知', value: 'unknown' },
] as const

const route = useRoute()
const router = useRouter()

// ?view=ops 是旧看板 source=admin 链接的落点，见 router 的 legacyLensPath
const view = ref((route.query.view as string) === 'ops' ? 'ops' : 'detail')

/**
 * 筛选状态以 URL 为准：看板下钻链接（utils/auditLink）只要拼好 query 就能落到
 * 正确的视图，刷新、复制链接给同事也都不丢筛选。
 */
interface Applied extends AuditFilterQuery {
  page: number
  size: number
}

function str(q: LocationQuery, k: string): string {
  const v = q[k]
  return typeof v === 'string' ? v : ''
}

/** 没指定时间窗时的默认：近 7 天。既能出汇总，也避免对全表计数、聚合。 */
function defaultRange(): { from: string; to: string } {
  return { from: dayjs().subtract(7, 'day').format(FMT), to: dayjs().format(FMT) }
}

function fromUrl(q: LocationQuery): Applied {
  const hasRange = str(q, 'from') && str(q, 'to')
  const range = hasRange ? { from: str(q, 'from'), to: str(q, 'to') } : defaultRange()
  const okRaw = str(q, 'ok')
  return {
    token_hash: str(q, 'token_hash') || undefined,
    role_code: str(q, 'role_code') || undefined,
    tool: str(q, 'tool') || undefined,
    table: str(q, 'table') || undefined,
    ok: okRaw === 'true' ? true : okRaw === 'false' ? false : undefined,
    slow: str(q, 'slow') === 'true' || undefined,
    source: (str(q, 'source') || undefined) as Applied['source'],
    ...range,
    page: Number(str(q, 'page')) || 1,
    size: Number(str(q, 'size')) || 50,
  }
}

function sameQuery(a: Record<string, string>, b: Record<string, string>): boolean {
  const ka = Object.keys(a)
  return ka.length === Object.keys(b).length && ka.every((k) => a[k] === b[k])
}

function toUrl(a: Applied): Record<string, string> {
  const out: Record<string, string> = {}
  for (const [k, v] of Object.entries(a)) {
    if (v === undefined) continue
    if (k === 'page' && v === 1) continue
    if (k === 'size' && v === 50) continue
    out[k] = String(v)
  }
  return out
}

const applied = reactive<Applied>(fromUrl(route.query))

const form = reactive({
  token_hash: '',
  role_code: '',
  tool: '',
  table: '',
  ok: '',
  source: '',
  slow: false,
  range: null as [string, string] | null,
})

function syncForm() {
  form.token_hash = applied.token_hash ?? ''
  form.role_code = applied.role_code ?? ''
  form.tool = applied.tool ?? ''
  form.table = applied.table ?? ''
  form.ok = applied.ok === undefined ? '' : String(applied.ok)
  form.source = applied.source ?? ''
  form.slow = !!applied.slow
  form.range = applied.from && applied.to ? [applied.from, applied.to] : null
}
syncForm()

const rows = ref<AuditLogItem[]>([])
const total = ref(0)
const tokenLabel = ref<string | null>(null)
const loading = ref(false)
const digest = ref<AuditDigest | null>(null)
const digestLoading = ref(false)

let seq = 0
async function loadList(my: number, f: AuditFilterQuery) {
  loading.value = true
  try {
    const res = await auditApi.query({ ...f, limit: applied.size, offset: (applied.page - 1) * applied.size })
    if (my !== seq) return
    rows.value = res.items
    total.value = res.total
    tokenLabel.value = res.token_label
  } finally {
    if (my === seq) loading.value = false
  }
}

async function loadDigest(my: number, f: AuditFilterQuery) {
  if (!(f.from && f.to)) {
    digest.value = null
    return
  }
  digestLoading.value = true
  try {
    const d = await auditApi.digest(f)
    if (my === seq) digest.value = d
  } finally {
    if (my === seq) digestLoading.value = false
  }
}

/** 明细与汇总互不依赖，并发请求；翻页不重算汇总。 */
function load(withDigest: boolean) {
  const my = ++seq
  // applied 里的空值都是 undefined（fromUrl / onSearch 已归一），axios 会自动略去
  const { page: _p, size: _s, ...f } = applied
  void Promise.all([loadList(my, f), withDigest ? loadDigest(my, f) : null])
}

/** 改了筛选：写回 URL（replace，不把每次查询塞进浏览器历史），表单跟着同步。 */
function apply(next: Partial<Applied>, withDigest = true) {
  Object.assign(applied, next)
  router.replace({ query: toUrl(applied) })
  syncForm()
  load(withDigest)
}

function onSearch() {
  apply({
    token_hash: form.token_hash.trim() || undefined,
    role_code: form.role_code.trim() || undefined,
    tool: form.tool.trim() || undefined,
    table: form.table.trim() || undefined,
    ok: form.ok === '' ? undefined : form.ok === 'true',
    slow: form.slow || undefined,
    source: (form.source || undefined) as Applied['source'],
    // 清空时间范围等于回到默认近 7 天：不带时间窗会对全表计数，刷新后也和 URL 对不上
    ...(form.range ? { from: form.range[0], to: form.range[1] } : defaultRange()),
    page: 1,
  })
}

function onPage(p: number) {
  apply({ page: p }, false)
}
function onSize(s: number) {
  apply({ size: s, page: 1 }, false)
}

type FilterKey = 'token_hash' | 'role_code' | 'tool' | 'table' | 'ok' | 'slow' | 'source' | 'range'

const SOURCE_LABEL: Record<string, string> = Object.fromEntries(SOURCE_OPTIONS.map((o) => [o.value, o.label]))

const activeTags = computed(() => {
  const t: Array<{ key: FilterKey; label: string }> = []
  if (applied.token_hash)
    t.push({
      key: 'token_hash',
      label: `分析师：${tokenLabel.value ?? applied.token_hash.slice(0, 8) + '…'}`,
    })
  if (applied.role_code) t.push({ key: 'role_code', label: `角色：${applied.role_code}` })
  if (applied.tool) t.push({ key: 'tool', label: `工具：${applied.tool}` })
  if (applied.table) t.push({ key: 'table', label: `表：${applied.table}` })
  if (applied.ok !== undefined) t.push({ key: 'ok', label: applied.ok ? '仅成功' : '仅失败' })
  if (applied.slow) t.push({ key: 'slow', label: '仅慢调用' })
  if (applied.source) t.push({ key: 'source', label: `来源：${SOURCE_LABEL[applied.source] ?? applied.source}` })
  if (applied.from && applied.to)
    t.push({ key: 'range', label: `${formatDateTime(applied.from)} ~ ${formatDateTime(applied.to)}` })
  return t
})

function removeFilter(key: FilterKey) {
  if (key === 'range') apply({ ...defaultRange(), page: 1 })
  else apply({ [key]: undefined, page: 1 })
}

const pick = (next: Partial<Applied>) => apply({ ...next, page: 1 })

const digestLine = computed(() => {
  const d = digest.value
  if (!d) return ''
  const parts = [`共 ${formatNum(d.calls)} 次调用`]
  if (!applied.token_hash) parts.push(`${formatNum(d.users)} 位分析师`)
  parts.push(`失败 ${formatNum(d.calls - d.ok_calls)} 次`, `慢调用 ${formatNum(d.slow_calls)} 次`)
  return parts.join('，')
})

const digestGroups = computed(() => {
  const d = digest.value
  if (!d) return []
  // 已按某维度筛过的那组没信息量（全是同一个值），hide 掉
  const groups: Array<{ title: string; items: DigestBucket[]; hide?: boolean; pick?: (k: string) => void }> = [
    { title: '常用工具', items: d.by_tool, hide: !!applied.tool, pick: (k) => pick({ tool: k }) },
    { title: '常用角色', items: d.by_role, hide: !!applied.role_code, pick: (k) => pick({ role_code: k }) },
    { title: '常用表', items: d.by_table, pick: (k) => pick({ table: k }) },
    { title: '常用模板', items: d.by_template },
    { title: '主要错误', items: d.by_err, hide: applied.ok === true, pick: () => pick({ ok: false }) },
  ]
  return groups.filter((g) => !g.hide)
})

function sqlOf(row: AuditLogItem): string {
  const s = row.details?.sql
  return typeof s === 'string' ? s : ''
}

const SHOWN_KEYS = new Set(['sql', 'sql_truncated', 'template_code', 'params'])
function otherDetails(row: AuditLogItem): string {
  const rest = Object.fromEntries(
    Object.entries(row.details ?? {}).filter(([k]) => !SHOWN_KEYS.has(k)),
  )
  return Object.keys(rest).length ? JSON.stringify(rest, null, 2) : ''
}

async function copy(text: string) {
  try {
    await copyText(text)
    ElMessage.success('已复制')
  } catch {
    ElMessage.warning('复制失败，请手动选中复制')
  }
}

function onExport() {
  exportCsv('调用明细.csv', rows.value, [
    { header: '时间', value: (r) => r.ts },
    { header: '工具', value: (r) => r.tool },
    { header: '结果', value: (r) => (r.ok ? '成功' : r.err_code || '失败') },
    { header: '提交者', value: (r) => r.submitter_label },
    { header: '角色包', value: (r) => r.role_pack_code ?? '' },
    { header: '模板', value: (r) => String(r.details?.template_code ?? '') },
    { header: '表', value: (r) => (r.tables ?? []).join(' / ') },
    { header: 'SQL', value: (r) => sqlOf(r) },
    { header: '耗时ms', value: (r) => r.latency_ms ?? '' },
    { header: '行数', value: (r) => r.rows_returned ?? '' },
  ])
}

// 进入页面（含从看板下钻过来）即查询；切回「调用明细」页签时也补一次
watch(
  view,
  (v, prev) => {
    if (prev !== undefined)
      router.replace({ query: v === 'ops' ? { view: 'ops' } : toUrl(applied) })
    if (v === 'detail') void load(true)
  },
  { immediate: true },
)

// 已在本页时地址被外部改了（点菜单、浏览器前进后退、又一个下钻链接）：组件被复用、
// 不会重新初始化，要按新地址重来。自己 router.replace 写回的地址与 applied 一致，跳过。
const ownPath = route.path
watch(
  () => route.query,
  (q) => {
    if (route.path !== ownPath) return
    if (str(q, 'view') === 'ops') {
      view.value = 'ops'
      return
    }
    const next = fromUrl(q)
    if (view.value === 'detail' && sameQuery(toUrl(next), toUrl(applied))) return
    Object.assign(applied, next)
    syncForm()
    if (view.value === 'ops') view.value = 'detail' // 由上面的 view watcher 写回地址并查询
    else {
      router.replace({ query: toUrl(applied) })
      load(true)
    }
  },
)
</script>

<style scoped>
.audit-tabs {
  margin-bottom: 4px;
}
.audit-form :deep(.el-form-item) {
  margin-bottom: 10px;
}
.filter-tags {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-bottom: 10px;
}
.digest-card {
  margin-bottom: 12px;
}
.digest-head {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}
.digest-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 16px;
}
.digest-title {
  font-size: var(--ht-font-size-xs);
  color: var(--ht-text-muted);
  margin-bottom: 4px;
}
.digest-item {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 13px;
  line-height: 1.7;
}
.digest-key {
  cursor: pointer;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.digest-note {
  margin: 6px 0 10px;
  font-size: var(--ht-font-size-xs);
}
.table-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 6px;
}
.expand-body {
  padding: 4px 16px 8px;
}
.expand-title {
  margin: 8px 0 4px;
  font-weight: 600;
  font-size: 13px;
}
.sql-scroll,
.json-block {
  margin: 0;
  max-height: 320px;
  overflow: auto;
}
.sql-preview {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: var(--ht-text-muted);
}
.mono {
  font-family: var(--ht-font-mono);
  font-size: 12px;
  white-space: nowrap;
}
.ml-6 {
  margin-left: 6px;
}
.table-tag {
  margin: 2px;
}
.warn-text {
  color: var(--el-color-danger);
}
.pager {
  margin-top: 10px;
  justify-content: flex-end;
}
</style>
