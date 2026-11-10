<template>
  <el-drawer
    v-model="visible"
    title="反馈 → 素材 → 提案 链路"
    direction="rtl"
    size="420px"
  >
    <div v-loading="loading" class="pipeline">
      <div v-if="error" class="pipeline-error">{{ error }}</div>

      <Section title="反馈" :empty="!feedback">
        <template v-if="feedback">
          <div class="line">
            <router-link :to="`/feedback/${feedback.id}`" class="link">
              #{{ feedback.id }}
            </router-link>
            <StatusTag :status="feedback.status" kind="feedback" variant="dot" />
          </div>
          <div class="meta">
            batch_id <code>{{ feedback.batch_id }}</code>
          </div>
          <div class="meta">user_label {{ feedback.user_label || '—' }}</div>
          <div class="meta">{{ formatDateTime(feedback.created_at) }}</div>
        </template>
        <template #empty>反馈尚未链接（或未提供 ID）</template>
      </Section>

      <div class="connector">↓</div>

      <Section title="素材" :empty="!material">
        <template v-if="material">
          <div class="line">
            <router-link :to="`/feedback-materials/${material.id}`" class="link">
              #{{ material.id }}
            </router-link>
            <StatusTag :status="material.status" kind="feedback_material" variant="dot" />
          </div>
          <div class="meta">
            类型
            <el-tag
              v-for="k in material.target_kinds"
              :key="k"
              size="small"
              type="info"
              effect="plain"
              style="margin-right: 4px"
            >
              {{ categoryLabel(k) }}
            </el-tag>
          </div>
          <div class="meta">消费 {{ material.consume_count }} 次</div>
        </template>
        <template #empty>该反馈未审核通过 / 暂无素材</template>
      </Section>

      <div class="connector">↓</div>

      <Section title="提案" :empty="proposals.length === 0">
        <template v-if="proposals.length > 0">
          <div v-for="p in proposals" :key="p.id" class="proposal-row">
            <router-link :to="`/change-proposals/${p.id}`" class="link">
              #{{ p.id }}
            </router-link>
            <StatusTag :status="p.status" kind="change_proposal" variant="dot" />
            <code class="code-inline">{{ p.target_code }}</code>
            <span class="muted">{{ formatDateTime(p.created_at) }}</span>
          </div>
        </template>
        <template #empty>暂无 Agent 提案</template>
      </Section>
    </div>
  </el-drawer>
</template>

<script setup lang="ts">
import { h, ref, type VNode } from 'vue'
import { feedbackApi, type FeedbackDetail } from '../api/feedback'
import {
  feedbackMaterialApi,
  type FeedbackMaterialDetail,
  type FeedbackMaterialProposal,
} from '../api/feedbackMaterials'
import { changeProposalApi } from '../api/changeProposals'
import StatusTag from './StatusTag.vue'
import { formatDateTime } from '../utils/format'
import { categoryLabel } from '../utils/enums'

const visible = ref(false)
const loading = ref(false)
const error = ref<string | null>(null)
const feedback = ref<FeedbackDetail | null>(null)
const material = ref<FeedbackMaterialDetail | null>(null)
const proposals = ref<FeedbackMaterialProposal[]>([])

/**
 * 小节卡片：标题 + 内容（或 empty 槽）。
 * 在 setup 内用 h() 直接定义，避免拆单独文件。
 */
const Section = (
  props: { title: string; empty: boolean },
  ctx: {
    slots: {
      default?: () => VNode | VNode[] | string
      empty?: () => VNode | VNode[] | string
    }
  },
) => {
  return h('div', { class: 'section' }, [
    h('div', { class: 'section-title' }, props.title),
    props.empty
      ? h(
          'div',
          { class: 'section-empty' },
          (ctx.slots.empty ? ctx.slots.empty() : '—') as VNode | VNode[] | string,
        )
      : h(
          'div',
          { class: 'section-body' },
          (ctx.slots.default ? ctx.slots.default() : '') as VNode | VNode[] | string,
        ),
  ])
}

interface OpenArgs {
  feedbackId?: number | null
  materialId?: number | null
  proposalId?: number | null
}

async function open(args: OpenArgs) {
  visible.value = true
  loading.value = true
  error.value = null
  feedback.value = null
  material.value = null
  proposals.value = []

  try {
    let feedbackId = args.feedbackId ?? null
    let materialId = args.materialId ?? null

    if (args.proposalId) {
      const p = await changeProposalApi.get(args.proposalId)
      if (p.source_material_id) materialId = p.source_material_id
      if (p.source_feedback) feedbackId = p.source_feedback
    }

    if (materialId) {
      const m = await feedbackMaterialApi.get(materialId)
      material.value = m
      proposals.value = m.proposals ?? []
      if (!feedbackId) feedbackId = m.source_feedback_id
    }

    if (feedbackId) {
      feedback.value = await feedbackApi.get(feedbackId)
    }
  } catch (e) {
    error.value = `加载链路失败：${(e as Error).message}`
  } finally {
    loading.value = false
  }
}

defineExpose({ open })
</script>

<style scoped>
.pipeline {
  display: flex;
  flex-direction: column;
  gap: var(--ht-space-2);
}
.pipeline-error {
  color: var(--ht-status-rejected);
  background: var(--ht-status-rejected-bg);
  border: 1px solid var(--ht-status-rejected);
  padding: var(--ht-space-2) var(--ht-space-3);
  border-radius: var(--ht-radius-sm);
}
.section {
  background: var(--ht-card-bg);
  border: 1px solid var(--ht-card-border);
  border-radius: var(--ht-radius-md);
  padding: var(--ht-space-3);
}
.section-title {
  color: var(--ht-text-muted);
  font-size: var(--ht-font-size-xs);
  font-weight: 600;
  letter-spacing: 0.5px;
  text-transform: uppercase;
  margin-bottom: var(--ht-space-2);
}
.section-empty {
  color: var(--ht-text-muted);
  font-size: var(--ht-font-size-sm);
}
.section-body {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.connector {
  text-align: center;
  color: var(--ht-text-muted);
  font-size: 20px;
  line-height: 1;
}
.line {
  display: flex;
  align-items: center;
  gap: var(--ht-space-2);
}
.link {
  color: var(--el-color-primary);
  font-weight: 600;
  font-family: var(--ht-font-mono);
}
.meta {
  color: var(--ht-text-muted);
  font-size: var(--ht-font-size-xs);
}
.proposal-row {
  display: flex;
  align-items: center;
  gap: var(--ht-space-2);
  font-size: var(--ht-font-size-sm);
  padding: 4px 0;
  border-top: 1px dashed var(--ht-card-border);
}
.proposal-row:first-child {
  border-top: 0;
}
.code-inline {
  font-family: var(--ht-font-mono);
  font-size: var(--ht-font-size-xs);
  color: var(--ht-text-strong);
}
.muted {
  margin-left: auto;
  color: var(--ht-text-muted);
  font-size: var(--ht-font-size-xs);
}
</style>
