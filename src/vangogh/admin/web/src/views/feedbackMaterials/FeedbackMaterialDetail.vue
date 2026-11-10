<template>
  <div class="page-head">
    <el-page-header @back="$router.push('/feedback-materials')" content="素材详情" />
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
      <StatusTag :status="detail.status" kind="feedback_material" />
    </el-descriptions-item>
    <el-descriptions-item label="来源反馈">
      <router-link
        :to="`/feedback/${detail.source_feedback_id}`"
        style="color: var(--el-color-primary)"
      >
        #{{ detail.source_feedback_id }}
      </router-link>
    </el-descriptions-item>
    <el-descriptions-item label="batch_id">{{ detail.batch_id }}</el-descriptions-item>
    <el-descriptions-item label="角色包">{{ formatRolePack(detail) }}</el-descriptions-item>
    <el-descriptions-item label="消费次数">{{ detail.consume_count }}</el-descriptions-item>
    <el-descriptions-item label="最近消费">
      {{ detail.last_consumed_at ? formatDateTime(detail.last_consumed_at) : '-' }}
    </el-descriptions-item>
    <el-descriptions-item label="最近提案">
      <router-link
        v-if="detail.last_proposal_id"
        :to="`/change-proposals/${detail.last_proposal_id}`"
        style="color: var(--el-color-primary)"
      >
        #{{ detail.last_proposal_id }}
      </router-link>
      <span v-else>-</span>
    </el-descriptions-item>
    <el-descriptions-item label="created_at">
      {{ formatDateTime(detail.created_at) }}
    </el-descriptions-item>
    <el-descriptions-item v-if="detail.archived_at" label="归档信息" :span="3">
      {{ detail.archived_by_display || '-' }} ·
      {{ formatDateTime(detail.archived_at) }}
      <span v-if="detail.archived_reason"> · {{ detail.archived_reason }}</span>
    </el-descriptions-item>
  </el-descriptions>

  <el-card v-if="detail" shadow="never" style="margin-top: 16px">
    <template #header>
      <div style="display: flex; align-items: center; gap: 8px">
        <span style="font-weight: 600">本轮会话场景与目标</span>
        <el-tag
          v-if="!detail.session_scenario || !detail.expected_outcome"
          type="warning"
          size="small"
        >
          旧数据无上下文
        </el-tag>
      </div>
    </template>
    <el-row :gutter="16">
      <el-col :span="12">
        <div class="ctx-label">会话场景（为什么提这些反馈）</div>
        <div class="ctx-body">{{ detail.session_scenario || '--' }}</div>
      </el-col>
      <el-col :span="12">
        <div class="ctx-label">期望效果与验收（怎样算被解决）</div>
        <div class="ctx-body">{{ detail.expected_outcome || '--' }}</div>
      </el-col>
    </el-row>
  </el-card>

  <div v-if="detail" class="actions">
    <el-input v-model="reason" placeholder="归档原因，可选" style="width: 280px" />
    <el-button
      v-if="detail.status !== 'archived'"
      type="warning"
      :disabled="!canWrite"
      @click="onArchive"
    >
      归档
    </el-button>
    <el-button v-else type="primary" :disabled="!canWrite" @click="onRestore">恢复</el-button>
  </div>

  <h3 style="margin-top: 24px">候选素材（{{ detail?.candidates?.length ?? 0 }}）</h3>
  <CandidateGroupList
    :candidates="(detail?.candidates ?? []) as Candidate[]"
    group-by="target"
    empty-hint="本素材无候选改动"
  />

  <h3 style="margin-top: 24px">关联提案（{{ detail?.proposals.length ?? 0 }}）</h3>
  <el-table v-if="detail?.proposals.length" :data="detail.proposals" border>
    <el-table-column label="ID" width="80">
      <template #default="{ row }">
        <router-link :to="`/change-proposals/${row.id}`" style="color: var(--el-color-primary)">
          #{{ row.id }}
        </router-link>
      </template>
    </el-table-column>
    <el-table-column label="类型" width="130">
      <template #default="{ row }">{{ categoryLabel(row.target_kind) }}</template>
    </el-table-column>
    <el-table-column prop="target_code" label="target_code" show-overflow-tooltip />
    <el-table-column label="状态" width="110">
      <template #default="{ row }">
        <StatusTag :status="row.status" kind="change_proposal" />
      </template>
    </el-table-column>
    <el-table-column label="提交人" width="110">
      <template #default="{ row }">
        <span v-if="row.created_by_display">{{ row.created_by_display }}</span>
        <span v-else style="color: var(--ht-text-muted)">—</span>
      </template>
    </el-table-column>
    <el-table-column label="创建时间" width="170">
      <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
    </el-table-column>
  </el-table>
  <el-empty v-else description="暂无关联提案" />
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Share } from '@element-plus/icons-vue'
import { feedbackMaterialApi, type FeedbackMaterialDetail } from '../../api/feedbackMaterials'
import StatusTag from '../../components/StatusTag.vue'
import PipelineSideDrawer from '../../components/PipelineSideDrawer.vue'
import CandidateGroupList, { type Candidate } from '../../components/CandidateGroupList.vue'
import { formatDateTime, formatRolePack } from '../../utils/format'
import { categoryLabel } from '../../utils/enums'
import { confirmDanger } from '../../utils/confirmDanger'
import { useAuthStore } from '../../stores/auth'

const route = useRoute()
const auth = useAuthStore()
const id = Number(route.params.id)
const detail = ref<FeedbackMaterialDetail | null>(null)
const reason = ref('')
const canWrite = computed(() => auth.hasPerm('feedback_materials.write'))

const pipelineRef = ref<InstanceType<typeof PipelineSideDrawer> | null>(null)

function openPipeline() {
  pipelineRef.value?.open({ materialId: id })
}

async function load() {
  detail.value = await feedbackMaterialApi.get(id)
}

async function onArchive() {
  const ok = await confirmDanger({
    title: '归档该素材？',
    content: '归档后默认不会再被 Agent 拉取；可在本页恢复。',
    confirmText: '归档',
    type: 'warning',
  })
  if (!ok) return
  await feedbackMaterialApi.archive(id, reason.value || undefined)
  ElMessage.success('已归档')
  await load()
}

async function onRestore() {
  const ok = await confirmDanger({
    title: '恢复该素材？',
    content:
      '恢复后将重新被 Agent 拉取。若来源反馈曾退回并重新采纳，恢复本条可能与新生成的素材并存，请先确认。',
    confirmText: '恢复',
    type: 'warning',
  })
  if (!ok) return
  await feedbackMaterialApi.restore(id)
  ElMessage.success('已恢复')
  await load()
}

onMounted(load)
</script>

<style scoped>
.actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 16px;
}
.ctx-label {
  color: #909399;
  font-size: 12px;
  margin-bottom: 4px;
}
.ctx-body {
  white-space: pre-wrap;
  line-height: 1.6;
  color: #303133;
}
.page-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--ht-space-3);
}
</style>
