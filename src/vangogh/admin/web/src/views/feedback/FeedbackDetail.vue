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
    :candidates="(detail?.candidates ?? []) as Candidate[]"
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
      </div>
      <!-- 已处理且有逐条明细：展示决策结果 -->
      <div v-else-if="decisionOf(index)" class="decision-row">
        <el-tag
          :type="decisionOf(index)!.decision === 'accept' ? 'success' : 'info'"
          size="small"
        >
          {{ decisionOf(index)!.decision === 'accept' ? '已采纳' : '已忽略' }}
        </el-tag>
        <span v-if="decisionOf(index)!.reason" class="decision-reason">
          原因：{{ decisionOf(index)!.reason }}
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
            提交决策（采纳 {{ acceptCount }} · 忽略 {{ rejectCount }}）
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
import { feedbackApi, isPartialAccepted, type FeedbackDetail } from '../../api/feedback'
import { QuestionFilled, Share } from '@element-plus/icons-vue'
import StatusTag from '../../components/StatusTag.vue'
import MarkdownView from '../../components/MarkdownView.vue'
import PipelineSideDrawer from '../../components/PipelineSideDrawer.vue'
import CandidateGroupList, { type Candidate } from '../../components/CandidateGroupList.vue'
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
  // 默认全部采纳，与飞书卡片 checker 默认全勾一致
  const init: Record<number, 'accept' | 'reject'> = {}
  ;(detail.value.candidates ?? []).forEach((_, i) => {
    init[i] = 'accept'
  })
  decisions.value = init
  rejectReasons.value = {}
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
  const ok = await confirmDanger(confirmMetaFor(acceptCount.value, candidates.length))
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
