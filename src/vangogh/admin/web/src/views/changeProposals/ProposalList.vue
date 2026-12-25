<template>
  <ScopedRolePackAlert noun="相关提案" />
  <ListPageHeader
    title="提案池"
    :total="rows.length"
    :filtered-total="lv.displayRows.value.length"
    v-model:keyword="lv.keyword.value"
    search-placeholder="搜索目标 code / summary"
    :filters-active="lv.isFiltering.value"
    @refresh="load"
    @clear-filters="lv.reset()"
  >
    <template #filters>
      <el-segmented v-model="statusFilter" :options="statusOptions" @change="onStatusChange" />
      <el-tooltip
        content="agent 创建提案与首次 revision 之间的过渡态，正常无需关注"
        placement="top"
      >
        <el-checkbox v-model="showDrafts" @change="onToggleDrafts">查看草稿</el-checkbox>
      </el-tooltip>
      <el-select
        v-model="kindFilter"
        placeholder="全部类型"
        clearable
        style="width: 160px"
        @change="load"
      >
        <el-option label="指标" value="metric" />
        <el-option label="SQL 模板" value="sql_template" />
        <el-option label="方法论" value="method" />
        <el-option label="表元数据" value="table_doc" />
        <el-option label="系统提示词" value="system_prompt" />
        <el-option label="工作流" value="workflow" />
        <el-option label="角色包版本" value="role_pack_version" />
      </el-select>
    </template>
  </ListPageHeader>

  <el-table
    ref="tableRef"
    :data="visibleRows"
    v-loading="loading"
    border
    :row-class-name="rowClassName"
    @sort-change="lv.onSortChange"
    @selection-change="onSelectionChange"
  >
    <el-table-column v-if="canWrite" type="selection" width="44" :selectable="isSelectable" />
    <el-table-column prop="id" label="ID" width="80" sortable="custom" />
    <el-table-column label="目标资产" min-width="240">
      <template #default="{ row }">
        <el-tag size="small" type="info" effect="plain">
          {{ categoryLabel(row.target_kind) }}
        </el-tag>
        <code class="code-inline">{{ row.target_code }}</code>
        <el-tag
          size="small"
          :type="row.kind === 'new' ? 'success' : 'warning'"
          effect="plain"
        >
          {{ row.kind === 'new' ? '新增' : '更新' }}
        </el-tag>
      </template>
    </el-table-column>
    <el-table-column label="状态" width="120">
      <template #default="{ row }">
        <StatusTag :status="row.status" kind="change_proposal" variant="dot" />
      </template>
    </el-table-column>
    <el-table-column label="提交人" width="110">
      <template #default="{ row }">
        <span v-if="row.created_by_display">{{ row.created_by_display }}</span>
        <span v-else style="color: var(--ht-text-muted)">—</span>
      </template>
    </el-table-column>
    <el-table-column label="合并/拒绝人" width="120">
      <template #default="{ row }">
        <span v-if="row.reviewer_display">{{ row.reviewer_display }}</span>
        <span v-else style="color: var(--ht-text-muted)">—</span>
      </template>
    </el-table-column>
    <el-table-column label="修订" width="140">
      <template #default="{ row }">
        <span>{{ row.revision_count }} 条</span>
        <!-- 这里不再显示 latest_revision.author：它是「哪个 agent 拟的稿」，
             与提交人是两个人，并排放窄列里更容易被读混，去详情页看 -->
        <template v-if="row.latest_revision">
          <span class="muted"> · 最新 </span>
          <StatusTag :status="row.latest_revision.source" kind="revision_source" />
        </template>
      </template>
    </el-table-column>
    <el-table-column label="来源" width="160">
      <template #default="{ row }">
        <router-link
          v-if="row.source_material_id"
          :to="`/feedback-materials/${row.source_material_id}`"
          class="link"
        >
          素材 #{{ row.source_material_id }}
        </router-link>
        <router-link
          v-else-if="row.source_feedback"
          :to="`/feedback/${row.source_feedback}`"
          class="link"
        >
          反馈 #{{ row.source_feedback }}
        </router-link>
        <span v-else style="color: var(--ht-text-muted)">—</span>
      </template>
    </el-table-column>
    <el-table-column prop="created_at" label="创建时间" width="160" sortable="custom">
      <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
    </el-table-column>
    <el-table-column label="操作" width="100" fixed="right">
      <template #default="{ row }">
        <el-button link type="primary" @click="$router.push(`/change-proposals/${row.id}`)">
          查看
        </el-button>
      </template>
    </el-table-column>
    <template #empty>
      <el-empty description="没有匹配的提案" :image-size="80">
        <el-button v-if="lv.isFiltering.value" link @click="lv.reset()">清除筛选</el-button>
      </el-empty>
    </template>
  </el-table>

  <BatchBar :count="selected.length" :disabled="bulkRunning" @clear="clearSelection">
    <el-button size="small" type="primary" :loading="bulkRunning" @click="bulkApply">
      批量合并
    </el-button>
    <el-button size="small" type="danger" :disabled="bulkRunning" @click="bulkReject">
      批量拒绝
    </el-button>
    <template #pager>
      <el-pagination
        v-model:current-page="page"
        v-model:page-size="pageSize"
        :total="lv.displayRows.value.length"
        :page-sizes="[20, 50, 100]"
        layout="total, sizes, prev, pager, next"
        background
      />
    </template>
  </BatchBar>

  <el-dialog
    v-model="resultVisible"
    :title="resultDialog.title"
    width="760px"
  >
    <el-table :data="resultDialog.rows" border max-height="420">
      <el-table-column prop="id" label="ID" width="70" />
      <el-table-column label="目标资产" min-width="200">
        <template #default="{ row }">
          <code class="code-inline">{{ row.target }}</code>
        </template>
      </el-table-column>
      <el-table-column label="结果" width="80">
        <template #default="{ row }">
          <StatusTag :status="row.outcome" kind="bulk_outcome" />
        </template>
      </el-table-column>
      <el-table-column prop="reason" label="原因" min-width="240" />
    </el-table>
    <template #footer>
      <el-button type="primary" @click="resultVisible = false">知道了</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  changeProposalApi,
  type ProposalListItem,
  type ProposalTargetKind,
} from '../../api/changeProposals'
import { isAuthExpired } from '../../api/client'
import type { AssetWarning } from '../../api/content'
import { humanizeAxiosError } from '../../api/errorMessages'
import StatusTag from '../../components/StatusTag.vue'
import ListPageHeader from '../../components/ListPageHeader.vue'
import ScopedRolePackAlert from '../../components/ScopedRolePackAlert.vue'
import BatchBar from '../../components/BatchBar.vue'
import { formatDateTime } from '../../utils/format'
import { categoryLabel } from '../../utils/enums'
import { useClientPagination } from '../../composables/useClientPagination'
import { useListView } from '../../composables/useListView'
import { useTableSelection } from '../../composables/useTableSelection'
import { confirmDanger } from '../../utils/confirmDanger'
import { REF_MERGE_WARNINGS_TITLE, notifyWarnings } from '../../utils/assetWarnings'
import { useAuthStore } from '../../stores/auth'

const route = useRoute()
const auth = useAuthStore()
const canWrite = computed(() => auth.hasPerm('change_proposals.write'))

const rows = ref<ProposalListItem[]>([])
const loading = ref(false)
const statusFilter = ref(typeof route.query.status === 'string' ? route.query.status : 'proposed')
const kindFilter = ref<ProposalTargetKind | ''>('')
const showDrafts = ref(false)

const statusOptions = [
  { label: '待复核', value: 'proposed' },
  { label: '已合入', value: 'merged' },
  { label: '已拒绝', value: 'rejected' },
  { label: '全部', value: '' },
]

const lv = useListView(rows, {
  searchAccessor: (r) => `${r.target_code} ${r.summary ?? ''}`,
  defaultSort: { by: 'id', order: 'desc' },
  onReset: () => {
    page.value = 1
  },
})

const { page, pageSize, visibleRows } = useClientPagination(lv.displayRows)

function onStatusChange() {
  // 草稿和正式状态互斥：切到非 draft 时关掉 showDrafts
  if (statusFilter.value !== 'draft') showDrafts.value = false
  void load()
}

function onToggleDrafts(val: boolean | string | number) {
  statusFilter.value = val ? 'draft' : 'proposed'
  void load()
}

async function load() {
  clearSelection()
  loading.value = true
  try {
    rows.value = await changeProposalApi.list({
      status: statusFilter.value || undefined,
      target_kind: (kindFilter.value || undefined) as ProposalTargetKind | undefined,
    })
    page.value = 1
  } finally {
    loading.value = false
  }
}

function rowClassName({ row }: { row: ProposalListItem }): string {
  // 待复核高亮，配合表格底色
  if (row.status === 'proposed') return 'row-pending'
  if (row.status === 'rejected') return 'row-rejected'
  return ''
}

// ---------------- 批量合并 / 拒绝 ----------------
// 逐条调用单条 apply / reject：成功即生效、失败单列原因，不做整批回滚。
// 只勾「待复核」：草稿是 agent 建提案到首个修订之间的过渡态，拒掉会让它后续提交失败。
// 角色包版本提案合并后要跳到草稿版本继续编排，可批量拒绝，批量合并时跳过。
interface BulkResult {
  id: number
  target: string
  outcome: 'ok' | 'failed' | 'skipped'
  reason: string
}

const { tableRef, selected, onSelectionChange, clearSelection } =
  useTableSelection<ProposalListItem>()
const bulkRunning = ref(false)
// 显隐与内容分开：关闭动画期间内容保持不变，不闪空表
const resultVisible = ref(false)
const resultDialog = ref<{ title: string; rows: BulkResult[] }>({ title: '', rows: [] })
function showResults(title: string, rows: BulkResult[]) {
  resultDialog.value = { title, rows }
  resultVisible.value = true
}

const isSelectable = (row: ProposalListItem) => row.status === 'proposed'

const targetLabel = (r: ProposalListItem) => `${categoryLabel(r.target_kind)} ${r.target_code}`
const toResult = (r: ProposalListItem, outcome: BulkResult['outcome'], reason = ''): BulkResult => ({
  id: r.id,
  target: targetLabel(r),
  outcome,
  reason,
})

/** 不能直接合并的原因；null 表示可合并 */
function applyBlocker(r: ProposalListItem): string | null {
  if (r.target_kind === 'role_pack_version') {
    return '角色包版本提案合并会生成草稿版本，需在详情页逐条合并'
  }
  if (r.selected_revision_id == null) return '没有修订，无内容可合并'
  if (r.selected_revision_source === 'candidate') {
    return '选中的是原始候选修订，需先在详情页采用 agent / 人工修订'
  }
  return null
}

async function runSequential(
  targets: ProposalListItem[],
  action: (r: ProposalListItem) => Promise<unknown>,
  verb: string,
): Promise<BulkResult[] | null> {
  const out: BulkResult[] = []
  for (const r of targets) {
    try {
      await action(r)
      out.push(toResult(r, 'ok'))
    } catch (e) {
      // 登录失效：拦截器已提示并跳登录页，剩余条目发了也是 401，直接中止
      if (isAuthExpired(e)) return null
      out.push(toResult(r, 'failed', humanizeAxiosError(e, `${verb}失败`)))
    }
  }
  return out
}

async function finishBulk(verb: string, list: BulkResult[]) {
  const ok = list.filter((x) => x.outcome === 'ok').length
  if (ok === list.length) {
    ElMessage.success(`已${verb} ${ok} 条提案`)
  } else {
    const failed = list.filter((x) => x.outcome === 'failed').length
    const skipped = list.length - ok - failed
    showResults(`批量${verb}：成功 ${ok} · 失败 ${failed} · 跳过 ${skipped}`, list)
  }
  await load()
}

async function bulkApply() {
  const skipped: BulkResult[] = []
  const targets: ProposalListItem[] = []
  for (const r of selected.value) {
    const reason = applyBlocker(r)
    if (reason) skipped.push(toResult(r, 'skipped', reason))
    else targets.push(r)
  }
  if (targets.length === 0) {
    showResults('选中的提案都不能直接合并', skipped)
    return
  }

  // 同一目标多条：后合的会整份覆盖先合的，必须由人挑一条
  const byTarget = new Map<string, ProposalListItem[]>()
  for (const r of targets) {
    const key = `${r.target_kind}:${r.target_code}`
    const group = byTarget.get(key)
    if (group) group.push(r)
    else byTarget.set(key, [r])
  }
  const conflicts = [...byTarget.values()].filter((g) => g.length > 1)
  if (conflicts.length > 0) {
    await ElMessageBox.alert(
      [
        '以下目标资产被选中了多条提案，合并时后一条会整份覆盖前一条。每个目标请只保留一条再批量合并：',
        ...conflicts.map((g) => `· ${targetLabel(g[0])}：#${g.map((r) => r.id).join('、#')}`),
      ].join('\n'),
      '存在同一目标的多条提案',
      { type: 'warning', customStyle: { whiteSpace: 'pre-line' } },
    ).catch(() => undefined)
    return
  }

  const lines = [
    `将把 ${targets.length} 条提案各自选中的修订写入对应资产，覆盖资产当前内容；引用这些资产的角色包版本会在角色包详情页提示过时。`,
  ]
  if (skipped.length > 0) {
    lines.push(`另有 ${skipped.length} 条不能直接合并，将跳过，原因在结束后列出。`)
  }
  const ok = await confirmDanger({
    title: `批量合并 ${targets.length} 条提案？`,
    content: lines,
    confirmText: '全部合并',
    type: 'warning',
    hint: '逐条执行：失败的不影响其余条目，结束后列出失败原因。',
  })
  if (!ok) return

  bulkRunning.value = true
  const warnings: AssetWarning[] = []
  try {
    const done = await runSequential(
      targets,
      async (r) => {
        const res = await changeProposalApi.apply(r.id, r.selected_revision_id!, {
          skipErrorToast: true,
        })
        for (const w of res.warnings ?? []) {
          warnings.push({ ...w, message: `${r.target_code}：${w.message}` })
        }
      },
      '合并',
    )
    notifyWarnings(warnings, REF_MERGE_WARNINGS_TITLE)
    if (done) await finishBulk('合并', [...done, ...skipped])
  } finally {
    bulkRunning.value = false
  }
}

async function bulkReject() {
  const targets = [...selected.value]
  const ok = await confirmDanger({
    title: `批量拒绝 ${targets.length} 条提案？`,
    content: '拒绝后不会写回资产；修订记录保留备查。',
    confirmText: '全部拒绝',
  })
  if (!ok) return
  bulkRunning.value = true
  try {
    const done = await runSequential(
      targets,
      (r) => changeProposalApi.reject(r.id, { skipErrorToast: true }),
      '拒绝',
    )
    if (done) await finishBulk('拒绝', done)
  } finally {
    bulkRunning.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.link {
  color: var(--el-color-primary);
}
.muted {
  color: var(--ht-text-muted);
  margin: 0 4px;
}
.code-inline {
  font-family: var(--ht-font-mono);
  font-size: var(--ht-font-size-sm);
  margin: 0 6px;
}
:deep(.row-pending) {
  background: var(--ht-status-pending-bg);
}
:deep(.row-rejected) {
  background: var(--ht-status-rejected-bg);
}
</style>
