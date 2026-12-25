<template>
  <div class="page-head">
    <el-page-header @back="$router.push('/feedback')" content="反馈详情" />
    <el-button :icon="Share" @click="openPipeline">链路视图</el-button>
  </div>
  <PipelineSideDrawer ref="pipelineRef" />

  <el-descriptions
    v-if="detail"
    title="基本信息"
    border
    :column="3"
    style="margin-top: 16px"
  >
    <el-descriptions-item label="ID">{{ detail.id }}</el-descriptions-item>
    <el-descriptions-item label="batch_id">{{ detail.batch_id }}</el-descriptions-item>
    <el-descriptions-item label="user_label">{{ detail.user_label }}</el-descriptions-item>
    <el-descriptions-item label="状态">
      <StatusTag :status="detail.status" kind="feedback" />
      <el-tag
        v-if="handledPartial"
        type="warning"
        size="small"
        style="margin-left: 6px"
      >
        部分采纳 {{ detail.accepted_candidate_count }}/{{ detail.candidates?.length ?? 0 }}
      </el-tag>
    </el-descriptions-item>
    <el-descriptions-item label="角色包">{{ formatRolePack(detail) }}</el-descriptions-item>
    <el-descriptions-item label="created_at">
      {{ formatDateTime(detail.created_at) }}
    </el-descriptions-item>
  </el-descriptions>

  <el-card v-if="detail" shadow="never" style="margin-top: 16px">
    <template #header>
      <div style="display: flex; align-items: center; gap: 8px">
        <span style="font-weight: 600">本轮会话场景与目标</span>
        <el-tag v-if="!hasContext" type="warning" size="small">旧数据无上下文</el-tag>
      </div>
    </template>
    <el-row :gutter="16">
      <el-col :span="12">
        <div class="ctx-label">会话场景（为什么提这些反馈）</div>
        <MarkdownView v-if="detail.session_scenario" :value="detail.session_scenario" />
        <div v-else class="ctx-empty">--</div>
      </el-col>
      <el-col :span="12">
        <div class="ctx-label">期望效果与验收（怎样算被解决）</div>
        <MarkdownView v-if="detail.expected_outcome" :value="detail.expected_outcome" />
        <div v-else class="ctx-empty">--</div>
      </el-col>
    </el-row>
  </el-card>

  <h3 style="margin-top: 24px">
    候选改动（{{ detail?.candidates?.length ?? 0 }}）
    <el-tooltip
      content="采纳＝沉淀为素材供 Agent 生成提案；忽略＝不进素材池，仅留决策记录"
      placement="top"
    >
      <el-icon class="hint-icon"><QuestionFilled /></el-icon>
    </el-tooltip>
  </h3>
  <CandidateGroupList
    :candidates="displayCandidates"
    group-by="category"
    empty-hint="本批反馈无候选改动"
  >
    <template #footer="{ index }">
      <!-- 待处理：逐条采纳/忽略选择 -->
      <div v-if="isPending && canWrite" class="decision-row">
        <el-segmented
          v-model="decisions[index]"
          :options="decisionOptions"
          size="small"
        />
        <el-input
          v-if="decisions[index] === 'reject'"
          v-model="rejectReasons[index]"
          placeholder="忽略原因（可选）"
          size="small"
          class="reject-reason"
        />
        <template v-else>
          <el-button link type="primary" size="small" @click="toggleRevision(index)">
            {{ revisionOpen[index] ? '收起修正' : '修正 / 补充' }}
          </el-button>
          <el-tag v-if="isEdited(index)" type="warning" size="small">已修正</el-tag>
          <el-tag v-else-if="noteOf(index)" type="primary" size="small">有审批说明</el-tag>
        </template>
      </div>
      <!-- 采纳时的修正区：修订版进素材池，下游 Agent 以此为准；原稿保留可对照 -->
      <div
        v-if="isPending && canWrite && decisions[index] === 'accept' && revisionOpen[index]"
        class="revision-panel"
      >
        <div class="text-muted revision-hint">
          反馈有价值但不完整或不全对时，在这里补充说明或直接改正文；提交后素材池存修订版，下游生成提案时以你的修正为准。
        </div>
        <el-form label-position="top" size="small">
          <el-form-item label="审批说明（补充 / 纠错意见，可选）">
            <el-input
              v-model="revisions[index].note"
              type="textarea"
              :autosize="{ minRows: 2, maxRows: 6 }"
              maxlength="2000"
              show-word-limit
              placeholder="例：口径应按支付时间而非下单时间；第 2 点不成立，不要改"
            />
          </el-form-item>
          <el-form-item label="概要">
            <el-input v-model="revisions[index].summary" :maxlength="maxLenOf(index, 'summary')" />
          </el-form-item>
          <el-form-item label="改动内容">
            <PlainTextarea
              v-model="revisions[index].diff_or_new"
              :min-rows="4"
              :max-rows="16"
              :maxlength="maxLenOf(index, 'diff_or_new')"
            />
          </el-form-item>
        </el-form>
        <div class="revision-actions">
          <el-alert
            v-if="hasAssetPayload(index)"
            type="info"
            :closable="false"
            show-icon
            title="该候选含结构化资产（不可在此编辑），生成提案时会以你修正后的正文为准重组"
          />
          <el-button
            size="small"
            :disabled="!isEdited(index)"
            @click="restoreOriginal(index)"
          >
            恢复原文
          </el-button>
        </div>
      </div>
      <!-- 已处理且有逐条明细：展示决策结果 -->
      <div v-if="!isPending && decisionOf(index)" class="decision-row">
        <el-tag
          :type="decisionOf(index)!.decision === 'accept' ? 'success' : 'info'"
          size="small"
        >
          {{ decisionOf(index)!.decision === 'accept' ? '已采纳' : '已忽略' }}
        </el-tag>
        <span v-if="decisionOf(index)!.reason" class="decision-reason">
          原因：{{ decisionOf(index)!.reason }}
        </span>
        <span v-if="decisionOf(index)!.revised" class="decision-reason">
          审批人已修正，上方为修订版
        </span>
      </div>
    </template>
  </CandidateGroupList>

  <el-divider />

  <el-form v-if="detail" inline label-width="80px" style="margin-top: 12px">
    <template v-if="isPending">
      <el-form-item label="备注">
        <el-input v-model="reason" placeholder="可选" style="width: 300px" />
      </el-form-item>
      <el-form-item>
        <el-tooltip
          content="对每条候选给出决策；≥1 条采纳将沉淀一条素材进入素材池，全忽略则不进"
          placement="top"
        >
          <el-button type="primary" :disabled="!canWrite" @click="onSubmitClick">
            提交决策（采纳 {{ acceptCount }} · 忽略 {{ rejectCount
            }}{{ revisedCount ? ` · 修正 ${revisedCount}` : '' }}）
          </el-button>
        </el-tooltip>
      </el-form-item>
    </template>
    <el-form-item v-else>
      <el-tooltip
        content="回到待处理，可重新采纳/忽略；未消费的旧素材自动归档，飞书卡片同步刷回待处理"
        placement="top"
      >
        <el-button type="warning" :disabled="!canWrite" @click="onRevertClick">
          退回重审
        </el-button>
      </el-tooltip>
    </el-form-item>
  </el-form>

</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  feedbackApi,
  isPartialAccepted,
  type CandidateEdits,
  type FeedbackDetail,
} from '../../api/feedback'
import { QuestionFilled, Share } from '@element-plus/icons-vue'
import StatusTag from '../../components/StatusTag.vue'
import MarkdownView from '../../components/MarkdownView.vue'
import PipelineSideDrawer from '../../components/PipelineSideDrawer.vue'
import CandidateGroupList, { type Candidate } from '../../components/CandidateGroupList.vue'
import PlainTextarea from '../../components/PlainTextarea.vue'
import { formatDateTime, formatRolePack } from '../../utils/format'
import { confirmDanger } from '../../utils/confirmDanger'
import { useAuthStore } from '../../stores/auth'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const id = computed(() => Number(route.params.id))
const detail = ref<FeedbackDetail | null>(null)
const reason = ref('')
// 逐条决策状态，键为候选在原始数组中的下标
const decisions = ref<Record<number, 'accept' | 'reject'>>({})
const rejectReasons = ref<Record<number, string>>({})
// 采纳时的修正草稿：预填原文；切到忽略时保留草稿但提交不发送
interface RevisionDraft {
  note: string
  summary: string
  diff_or_new: string
}
const revisions = ref<Record<number, RevisionDraft>>({})
const revisionOpen = ref<Record<number, boolean>>({})

const decisionOptions = [
  { label: '采纳', value: 'accept' },
  { label: '忽略', value: 'reject' },
]

const canWrite = computed(() => auth.hasPerm('feedback.write'))
const isPending = computed(() => detail.value?.status === 'new')
const hasContext = computed(
  () => !!(detail.value?.session_scenario && detail.value?.expected_outcome),
)
const handledPartial = computed(() => {
  const d = detail.value
  return (
    !!d &&
    isPartialAccepted(d.status, d.accepted_candidate_count, d.candidates?.length ?? 0)
  )
})

const acceptCount = computed(
  () => Object.values(decisions.value).filter((v) => v === 'accept').length,
)
const rejectCount = computed(
  () => (detail.value?.candidates?.length ?? 0) - acceptCount.value,
)

function originalOf(index: number): Candidate {
  return ((detail.value?.candidates ?? [])[index] ?? {}) as Candidate
}

const EDITABLE_FIELDS = { summary: '概要', diff_or_new: '改动内容' } as const
type EditableField = keyof typeof EDITABLE_FIELDS
// 与后端 REVISION_MAX_LEN 一致；原文更长时以原文长度为准
const REVISION_MAX_LEN: Record<EditableField, number> = { summary: 2000, diff_or_new: 20000 }

// 老数据 / 异常客户端可能把正文存成非字符串，统一转成文本，避免 .trim() 崩页
function asText(v: unknown): string {
  if (v == null) return ''
  return typeof v === 'string' ? v : JSON.stringify(v, null, 2)
}

function origText(index: number, f: EditableField): string {
  return asText(originalOf(index)[f])
}

function maxLenOf(index: number, f: EditableField): number {
  return Math.max(REVISION_MAX_LEN[f], origText(index, f).length)
}

// 每条候选相对原文的改动（去首尾空白后相同视为未改，与后端口径一致），模板与提交共用一份
const editsByIndex = computed(() => {
  const out: Record<number, CandidateEdits> = {}
  for (const [k, r] of Object.entries(revisions.value)) {
    const edits: CandidateEdits = {}
    for (const f of Object.keys(EDITABLE_FIELDS) as EditableField[]) {
      if (r[f].trim() !== origText(Number(k), f).trim()) edits[f] = r[f]
    }
    out[Number(k)] = edits
  }
  return out
})

function editsOf(index: number): CandidateEdits {
  return editsByIndex.value[index] ?? {}
}

function noteOf(index: number): string {
  return revisions.value[index]?.note.trim() ?? ''
}

function isEdited(index: number): boolean {
  return Object.keys(editsOf(index)).length > 0
}

function hasAssetPayload(index: number): boolean {
  return originalOf(index).asset_payload != null
}

function toggleRevision(index: number) {
  revisionOpen.value[index] = !revisionOpen.value[index]
}

function restoreOriginal(index: number) {
  const r = revisions.value[index]
  r.summary = origText(index, 'summary')
  r.diff_or_new = origText(index, 'diff_or_new')
}

const revisedCount = computed(
  () =>
    Object.keys(revisions.value).filter(
      (k) =>
        decisions.value[Number(k)] === 'accept' &&
        (isEdited(Number(k)) || !!noteOf(Number(k))),
    ).length,
)

// 已处理反馈用后端合成的修订版（与素材池同形，见 feedback_approval_svc.display_candidates）
const displayCandidates = computed<Candidate[]>(
  () =>
    ((isPending.value ? detail.value?.candidates : detail.value?.display_candidates) ??
      detail.value?.candidates ??
      []) as Candidate[],
)

const decisionByIndex = computed(
  () => new Map((detail.value?.candidate_decisions ?? []).map((d) => [d.index, d])),
)

function decisionOf(index: number) {
  return decisionByIndex.value.get(index) ?? null
}

const pipelineRef = ref<InstanceType<typeof PipelineSideDrawer> | null>(null)

function openPipeline() {
  pipelineRef.value?.open({ feedbackId: id.value })
}

async function load() {
  detail.value = null
  reason.value = ''
  detail.value = await feedbackApi.get(id.value)
  // 默认全部采纳
  const init: Record<number, 'accept' | 'reject'> = {}
  ;(detail.value.candidates ?? []).forEach((_, i) => {
    init[i] = 'accept'
  })
  decisions.value = init
  rejectReasons.value = {}
  const drafts: Record<number, RevisionDraft> = {}
  ;((detail.value.candidates ?? []) as Candidate[]).forEach((c, i) => {
    drafts[i] = { note: '', summary: asText(c.summary), diff_or_new: asText(c.diff_or_new) }
  })
  revisions.value = drafts
  revisionOpen.value = {}
}

function emptyEditField(): string | null {
  for (const [k, v] of Object.entries(decisions.value)) {
    if (v !== 'accept') continue
    const edits = editsOf(Number(k))
    for (const f of Object.keys(EDITABLE_FIELDS) as EditableField[]) {
      if (edits[f] !== undefined && !edits[f]!.trim())
        return `第 ${Number(k) + 1} 条候选的${EDITABLE_FIELDS[f]}`
    }
  }
  return null
}

function confirmMetaFor(accepts: number, total: number) {
  if (accepts === total)
    return {
      title: '审核通过并进入素材池？',
      content: `将把本批 ${total} 条候选改动全部沉淀为一条反馈素材，尚不会生成提案或写回内容资产。`,
      confirmText: '入素材池',
      type: 'warning' as const,
    }
  if (accepts === 0)
    return {
      title: '忽略该反馈？',
      content:
        '全部候选均被忽略，不会进入素材池；决策明细留作审计记录，此后可通过「退回重审」重新处理。',
      confirmText: '忽略',
    }
  return {
    title: '部分采纳该反馈？',
    content: `采纳 ${accepts} 条沉淀为反馈素材，忽略 ${total - accepts} 条（此后可通过「退回重审」重新处理）。`,
    confirmText: `采纳 ${accepts}/${total} 条`,
    type: 'warning' as const,
  }
}

async function onRevertClick() {
  let revertReason: string | undefined
  try {
    const r = await ElMessageBox.prompt(
      '反馈将回到「待处理」，可重新逐条采纳/忽略；关联的未消费素材将被自动归档' +
        '（已消费素材与已生成的提案不受影响）；已发送的飞书卡片会刷回待处理态。',
      '退回该反馈重审？',
      {
        confirmButtonText: '退回重审',
        cancelButtonText: '取消',
        inputPlaceholder: '退回原因（可选，将写入归档记录与审计日志）',
        type: 'warning',
      },
    )
    revertReason = r.value || undefined
  } catch {
    return // 用户取消
  }
  try {
    await feedbackApi.revert(id.value, revertReason)
    ElMessage.success(`已退回 #${id.value}，重新进入待处理`)
    await load()
  } catch {
    // 拦截器已 toast
  }
}

async function onSubmitClick() {
  const candidates = detail.value?.candidates ?? []
  const empty = emptyEditField()
  if (empty) {
    ElMessage.warning(`${empty}不能改为空；不需要这条请选择忽略`)
    return
  }
  const meta = confirmMetaFor(acceptCount.value, candidates.length)
  const ok = await confirmDanger(
    revisedCount.value
      ? {
          ...meta,
          content: [
            meta.content,
            `其中 ${revisedCount.value} 条带审批人修正 / 说明：素材池存修订版，原稿保留可对照。`,
          ],
        }
      : meta,
  )
  if (!ok) return
  try {
    const r = await feedbackApi.resolve(
      id.value,
      candidates.map((c, i) => ({
        candidate_id: (c.id as string | undefined) ?? null,
        decision: decisions.value[i],
        reason:
          decisions.value[i] === 'reject'
            ? rejectReasons.value[i] || null
            : null,
        ...(decisions.value[i] === 'accept'
          ? {
              note: noteOf(i) || null,
              edits: isEdited(i) ? editsOf(i) : null,
            }
          : {}),
      })),
      reason.value || undefined,
    )
    const base =
      r.accepted_candidate_count === 0
        ? '已忽略'
        : r.accepted_candidate_count < r.candidate_count
          ? `已采纳 ${r.accepted_candidate_count}/${r.candidate_count} 条，入素材池 #${r.material_id}`
          : r.created
            ? `已入素材池 #${r.material_id}`
            : `素材池已存在 #${r.material_id}`
    await goToNextOrBack(base)
  } catch {
    // 拦截器已 toast
  }
}

async function goToNextOrBack(prefix: string) {
  let nextId: number | null = null
  try {
    const list = await feedbackApi.list('new')
    const sorted = [...list].sort((a, b) => b.id - a.id)
    nextId = sorted.find((r) => r.id !== id.value)?.id ?? null
  } catch {
    // 列表拉取失败时退回列表页
  }
  if (nextId != null) {
    ElMessage.success(`${prefix}，跳转下一条 #${nextId}`)
    router.push(`/feedback/${nextId}`)
  } else {
    ElMessage.success(`${prefix}，待处理队列已清空`)
    router.push('/feedback')
  }
}

onMounted(load)
watch(id, load)
</script>

<style scoped>
.ctx-label {
  color: var(--ht-text-muted);
  font-size: var(--ht-font-size-xs);
  margin-bottom: var(--ht-space-1);
}
.ctx-empty {
  color: var(--ht-text-muted);
}
.page-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--ht-space-3);
}
.decision-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px dashed var(--el-border-color-lighter);
}
.revision-panel {
  margin-top: 8px;
  padding: 10px 12px;
  background: var(--el-fill-color-lighter);
  border-radius: 4px;
}
.revision-hint {
  margin-bottom: 8px;
}
.revision-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  justify-content: flex-end;
}
.revision-actions .el-alert {
  flex: 1;
}
.reject-reason {
  width: 260px;
}
.decision-reason {
  color: var(--ht-text-muted);
  font-size: 12px;
}
.hint-icon {
  color: var(--ht-text-muted);
  font-size: 14px;
  vertical-align: -2px;
  cursor: help;
}
</style>
