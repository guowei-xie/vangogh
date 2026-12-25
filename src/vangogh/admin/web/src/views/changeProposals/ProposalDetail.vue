<template>
  <div class="page-head">
    <el-page-header @back="$router.push('/change-proposals')" content="提案池详情" />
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
    <el-descriptions-item label="状态">
      <StatusTag :status="detail.status" kind="change_proposal" />
    </el-descriptions-item>
    <el-descriptions-item label="类型">
      <el-tag size="small" type="info">{{ categoryLabel(detail.target_kind) }}</el-tag>
      <el-tag
        size="small"
        :type="detail.kind === 'new' ? 'success' : 'warning'"
        style="margin-left: 6px"
      >
        {{ detail.kind === 'new' ? '新增' : '更新' }}
      </el-tag>
    </el-descriptions-item>
    <el-descriptions-item label="target_code">
      <span style="font-family: monospace">{{ detail.target_code }}</span>
    </el-descriptions-item>
    <el-descriptions-item label="来源">
      <router-link
        v-if="detail.source_material_id"
        :to="`/feedback-materials/${detail.source_material_id}`"
        style="color: var(--el-color-primary)"
      >
        素材 #{{ detail.source_material_id }}
      </router-link>
      <router-link
        v-else-if="detail.source_feedback"
        :to="`/feedback/${detail.source_feedback}`"
        style="color: var(--el-color-primary)"
      >
        反馈 #{{ detail.source_feedback }}
      </router-link>
      <span v-else>-</span>
    </el-descriptions-item>
    <el-descriptions-item label="提交人">
      {{ detail.created_by_display || '-' }}
    </el-descriptions-item>
    <el-descriptions-item label="合并/拒绝人">
      {{ detail.reviewer_display || '-' }}
    </el-descriptions-item>
    <el-descriptions-item label="创建时间">
      {{ formatDateTime(detail.created_at) }}
    </el-descriptions-item>
    <el-descriptions-item v-if="detail.merged_at" label="合并时间">
      {{ formatDateTime(detail.merged_at) }}
    </el-descriptions-item>
    <el-descriptions-item label="摘要" :span="3">
      {{ detail.summary || '-' }}
    </el-descriptions-item>
  </el-descriptions>

  <div v-if="detail" class="body-grid">
    <div class="revisions-col">
      <div class="col-title">
        修订列表（{{ detail.revisions.length }}）
        <el-button
          size="small"
          type="primary"
          plain
          style="margin-left: 12px"
          :disabled="actionDisabled || !selectedRevision"
          @click="openEditor"
        >
          编辑提案
        </el-button>
      </div>
      <el-card
        v-for="r in detail.revisions"
        :key="r.id"
        shadow="hover"
        :class="{ 'rev-card': true, selected: r.id === selectedId }"
        @click="selectedId = r.id"
      >
        <div class="rev-head">
          <StatusTag :status="r.source" kind="revision_source" />
          <span class="rev-author">{{ r.author_display || '—' }}</span>
          <span v-if="r.model_name" class="rev-model">· {{ r.model_name }}</span>
          <el-tag
            v-if="r.id === detail.selected_revision_id"
            size="small"
            type="primary"
            style="margin-left: auto"
          >
            当前选中
          </el-tag>
        </div>
        <div class="rev-time">{{ formatDateTime(r.created_at) }}</div>
        <div v-if="r.rationale" class="rev-rationale">{{ r.rationale }}</div>
        <div class="rev-actions">
          <el-button
            size="small"
            :disabled="r.id === detail.selected_revision_id || actionDisabled"
            @click.stop="onSelect(r.id)"
          >
            采用此修订
          </el-button>
        </div>
      </el-card>
    </div>

    <div class="payload-col">
      <div class="col-title">
        Payload 对比
        <span v-if="selectedRevision" class="payload-sub">
          (base ↔ {{ revisionSourceLabel(selectedRevision.source) }})
        </span>
      </div>
      <PayloadDiff
        v-if="selectedRevision"
        :base="detail.base_payload"
        :current="selectedRevision.payload"
        :target-kind="detail.target_kind"
      />
      <el-empty v-else description="选择左侧任一修订查看 payload" />
    </div>
  </div>

  <el-divider />

  <el-alert
    v-if="handoffRolePacks.length && !actionDisabled"
    type="warning"
    :closable="false"
    show-icon
    :title="`该提案同时影响其它角色包（${handoffRolePacks.join('、')}），应用与拒绝需移交全量视角运营；你仍可添加修订。`"
    style="margin-top: 12px"
  />
  <el-form inline label-width="80px" style="margin-top: 12px">
    <el-form-item>
      <el-button
        type="primary"
        :disabled="!canApply"
        @click="onApply"
      >
        应用并合并
      </el-button>
      <el-button
        type="danger"
        :disabled="actionDisabled || !canWrite || handoffRolePacks.length > 0"
        style="margin-left: 8px"
        @click="onReject"
      >
        拒绝
      </el-button>
    </el-form-item>
  </el-form>

  <el-dialog v-model="editorOpen" title="编辑提案" width="720">
    <p style="color: #909399; margin-top: 0">
      基于当前选中修订创建一条人工编辑修订，提交后会自动选中；原始修订保留用于追溯。author 由已登录身份自动写入。
    </p>
    <el-form label-position="top">
      <el-form-item label="rationale">
        <el-input v-model="editorRationale" type="textarea" :rows="2" />
      </el-form-item>
      <el-form-item label="payload">
        <el-input v-model="editorPayloadText" type="textarea" :rows="18" />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="editorOpen = false">取消</el-button>
      <el-button type="primary" :disabled="!canWrite" @click="onSubmitEdit">
        提交并采用
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Share } from '@element-plus/icons-vue'
import PipelineSideDrawer from '../../components/PipelineSideDrawer.vue'
import {
  changeProposalApi,
  type ProposalDetail,
  type ProposalRevision,
  type RevisionSource,
} from '../../api/changeProposals'
import StatusTag from '../../components/StatusTag.vue'
import PayloadDiff from '../../components/PayloadDiff.vue'
import { formatDateTime } from '../../utils/format'
import { categoryLabel, statusMeta } from '../../utils/enums'
import { confirmDanger } from '../../utils/confirmDanger'
import {
  COMPOSE_WARNINGS_TITLE,
  REF_MERGE_WARNINGS_TITLE,
  REF_SUBMIT_WARNINGS_TITLE,
  notifyWarnings,
} from '../../utils/assetWarnings'
import { useAuthStore } from '../../stores/auth'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const id = Number(route.params.id)
const pipelineRef = ref<InstanceType<typeof PipelineSideDrawer> | null>(null)
function openPipeline() {
  pipelineRef.value?.open({ proposalId: id })
}
const detail = ref<ProposalDetail | null>(null)
const selectedId = ref<number | null>(null)
const editorOpen = ref(false)
const editorRationale = ref('')
const editorPayloadText = ref('{\n  \n}')

const actionDisabled = computed(
  () => detail.value?.status === 'merged' || detail.value?.status === 'rejected',
)
const canWrite = computed(() => auth.hasPerm('change_proposals.write'))

const selectedRevision = computed<ProposalRevision | null>(() => {
  if (!detail.value || selectedId.value == null) return null
  return detail.value.revisions.find((r) => r.id === selectedId.value) ?? null
})

// 角色运营（绑定了角色包）对「还影响其它角色包」的提案只能参与、不能落地：
// 这里列出那些其它角色包的名字，非空时置灰应用 / 拒绝并给出移交提示。服务端同样会拦（SCOPE_DENIED）。
const handoffRolePacks = computed<string[]>(() => {
  const own = auth.scopedRolePack
  if (!own) return []
  return (detail.value?.affected_role_packs ?? [])
    .filter((rp) => rp.id !== own.id)
    .map((rp) => rp.name)
})

const canApply = computed(() => {
  if (!canWrite.value || actionDisabled.value || !selectedRevision.value) return false
  if (handoffRolePacks.value.length > 0) return false
  return selectedRevision.value.source !== 'candidate'
})

const isRolePackVersionProposal = computed(
  () => detail.value?.target_kind === 'role_pack_version',
)

function revisionSourceLabel(s: RevisionSource) {
  return statusMeta('revision_source', s).text
}

async function load() {
  detail.value = await changeProposalApi.get(id)
  if (detail.value) {
    selectedId.value =
      detail.value.selected_revision_id ?? detail.value.revisions[0]?.id ?? null
  }
}

async function onSelect(revisionId: number) {
  try {
    await changeProposalApi.select(id, revisionId)
    ElMessage.success('已采用')
    await load()
  } catch {
    // 拦截器已 toast
  }
}

async function onApply() {
  if (!selectedRevision.value) return
  const selectedPayload = selectedRevision.value.payload
  const versionText =
    typeof selectedPayload.version === 'string' ? ` ${selectedPayload.version}` : ''
  const ok = await confirmDanger({
    title: isRolePackVersionProposal.value ? '创建角色包草稿版本？' : '应用并合并？',
    content: isRolePackVersionProposal.value
      ? `将创建角色包 ${detail.value!.target_code} 的草稿版本${versionText}；不会发布，current_version 不会变化。`
      : `将把选中修订写入 ${categoryLabel(detail.value!.target_kind)} ${detail.value!.target_code}；引用该资产的角色包版本会在角色包详情页提示过时。`,
    confirmText: isRolePackVersionProposal.value ? '创建草稿版本' : '应用并合并',
    type: 'warning',
  })
  if (!ok) return
  try {
    const res = await changeProposalApi.apply(id, selectedRevision.value.id)
    notifyWarnings(
      res.warnings,
      isRolePackVersionProposal.value ? COMPOSE_WARNINGS_TITLE : REF_MERGE_WARNINGS_TITLE,
    )
    if (isRolePackVersionProposal.value) {
      ElMessage.success('已创建角色包草稿版本')
      router.push(`/role-packs/${detail.value!.target_code}`)
    } else {
      ElMessage.success('已写回资产')
      router.push('/change-proposals')
    }
  } catch {
    // 拦截器已 toast
  }
}

async function onReject() {
  const ok = await confirmDanger({
    title: '拒绝该提案？',
    content: '拒绝后不会写回资产；修订记录保留备查。',
    confirmText: '拒绝',
  })
  if (!ok) return
  try {
    await changeProposalApi.reject(id)
    ElMessage.success('已拒绝')
    router.push('/change-proposals')
  } catch {
    // 拦截器已 toast
  }
}

function openEditor() {
  if (!selectedRevision.value) {
    ElMessage.warning('请先选择一条修订')
    return
  }
  const payload =
    selectedRevision.value.source === 'candidate' && detail.value?.base_payload
      ? detail.value.base_payload
      : selectedRevision.value.payload
  editorPayloadText.value = JSON.stringify(payload, null, 2)
  editorRationale.value = selectedRevision.value.rationale ?? ''
  editorOpen.value = true
}

async function onSubmitEdit() {
  let parsed: Record<string, unknown>
  try {
    parsed = JSON.parse(editorPayloadText.value)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      throw new Error('not an object')
    }
  } catch {
    ElMessage.error('payload 不是合法 JSON 对象')
    return
  }
  try {
    const result = await changeProposalApi.addRevision(id, {
      source: 'human',
      payload: parsed,
      rationale: editorRationale.value || undefined,
    })
    editorOpen.value = false
    editorRationale.value = ''
    editorPayloadText.value = '{\n  \n}'
    selectedId.value = result.revision_id
    ElMessage.success('编辑已提交并采用')
    notifyWarnings(result.warnings, REF_SUBMIT_WARNINGS_TITLE)
    await load()
    selectedId.value = result.revision_id
  } catch {
    // 拦截器已 toast
  }
}

onMounted(load)
</script>

<style scoped>
.body-grid {
  display: grid;
  grid-template-columns: 360px 1fr;
  gap: 16px;
  margin-top: 16px;
}
.col-title {
  font-size: 14px;
  font-weight: 600;
  color: #303133;
  margin-bottom: 10px;
  display: flex;
  align-items: center;
}
.payload-sub {
  margin-left: 8px;
  font-weight: 400;
  color: #909399;
  font-size: 12px;
}
.rev-card {
  margin-bottom: 10px;
  cursor: pointer;
  transition: border-color 0.15s;
}
.rev-card.selected {
  border-color: var(--el-color-primary);
  box-shadow: 0 0 0 1px var(--el-color-primary) inset;
}
.rev-head {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  margin-bottom: 4px;
}
.rev-author {
  color: #303133;
  font-weight: 500;
}
.rev-model {
  color: #909399;
  font-size: 12px;
}
.rev-time {
  color: #909399;
  font-size: 12px;
}
.rev-rationale {
  color: #606266;
  font-size: 13px;
  margin: 8px 0;
  line-height: 1.5;
}
.rev-actions {
  margin-top: 8px;
}
.page-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--ht-space-3);
}
</style>
