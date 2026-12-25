<template>
  <div v-if="!candidates.length" class="empty">{{ emptyHint }}</div>
  <div v-for="(group, cat) in grouped" :key="cat" class="cat-group">
    <h4 class="cat-title">
      <span class="cat-label">{{ categoryLabel(cat) }}</span>
      <span class="cat-count">{{ group.length }} 条</span>
    </h4>
    <el-card v-for="{ c, i } in group" :key="i" shadow="hover" class="cand-card">
      <div class="cand-head">
        <span class="cand-id">{{ c.id ?? `#${i + 1}` }}</span>
        <span class="cand-target">
          → {{ c.target_code ?? c.target_file ?? '-' }}
        </span>
        <el-tag v-if="c.reviewer_edited" size="small" type="warning">已修正</el-tag>
        <el-tag v-else-if="c.reviewer_note" size="small" type="primary">有审批说明</el-tag>
        <el-tag size="small" :type="changeTypeTag(c.change_type)">
          {{ c.change_type ?? 'add' }}
        </el-tag>
      </div>
      <div class="cand-summary">{{ c.summary }}</div>
      <pre v-if="c.diff_or_new" class="diff-block" v-html="renderDiff(c.diff_or_new)" />
      <div v-if="c.risk" class="risk-line">
        <el-icon><Warning /></el-icon> 风险：{{ c.risk }}
      </div>
      <!-- 审批人修正：上方正文已是修订版，原稿折叠对照 -->
      <div v-if="c.reviewer_note" class="reviewer-note">
        <span class="reviewer-label">审批说明{{ c.reviewed_by ? `（${c.reviewed_by}）` : '' }}：</span>
        <span class="reviewer-text">{{ c.reviewer_note }}</span>
      </div>
      <el-collapse v-if="c.original" class="original-collapse">
        <el-collapse-item :title="`查看提交人原稿（被修改：${originalFieldLabels(c.original)}）`">
          <div v-if="c.original.summary != null" class="original-field">
            <div class="text-muted original-label">原概要</div>
            <div class="cand-summary">{{ c.original.summary }}</div>
          </div>
          <div v-if="c.original.diff_or_new != null" class="original-field">
            <div class="text-muted original-label">原改动内容</div>
            <pre class="diff-block" v-html="renderDiff(c.original.diff_or_new)" />
          </div>
        </el-collapse-item>
      </el-collapse>
      <!-- 消费方按需注入卡片尾部内容；index 为候选在原始数组中的下标 -->
      <slot name="footer" :candidate="c" :index="i" />
    </el-card>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { Warning } from '@element-plus/icons-vue'
import { categoryLabel } from '../utils/enums'
import { renderDiff } from '../utils/renderDiff'

export interface Candidate {
  id?: string
  category?: string
  target_kind?: string
  target_code?: string
  target_file?: string
  summary?: string
  change_type?: string
  diff_or_new?: string
  risk?: string
  asset_payload?: unknown
  /** 以下为审批人修正字段（素材候选自带；已处理反馈由决策明细合成） */
  reviewer_edited?: boolean
  reviewer_note?: string
  reviewed_by?: string
  original?: { summary?: string; diff_or_new?: string }
}

/** 分组键来源：
 * - 'category'：FeedbackDetail 用，候选只有 category 一个字段
 * - 'target'：FeedbackMaterialDetail 用，优先 target_kind，回退 category
 */
const props = withDefaults(
  defineProps<{
    candidates: Candidate[]
    groupBy?: 'category' | 'target'
    emptyHint?: string
  }>(),
  { groupBy: 'category', emptyHint: '无候选改动' },
)

// 分组会打乱原始顺序，条目携带原始下标 i，供逐条决策等场景与候选数组对齐
const grouped = computed<Record<string, { c: Candidate; i: number }[]>>(() => {
  const out: Record<string, { c: Candidate; i: number }[]> = {}
  props.candidates.forEach((c, i) => {
    const k =
      props.groupBy === 'target'
        ? c.target_kind ?? c.category ?? 'unknown'
        : c.category ?? 'unknown'
    if (!out[k]) out[k] = []
    out[k].push({ c, i })
  })
  return out
})

const FIELD_LABELS: Record<string, string> = { summary: '概要', diff_or_new: '改动内容' }

function originalFieldLabels(original: Record<string, unknown>): string {
  return Object.keys(original)
    .map((k) => FIELD_LABELS[k] ?? k)
    .join('、')
}

function changeTypeTag(t: string | undefined): 'success' | 'warning' | 'danger' | 'info' {
  if (t === 'add') return 'success'
  if (t === 'modify' || t === 'update') return 'warning'
  if (t === 'remove') return 'danger'
  return 'info'
}
</script>

<style scoped>
.empty {
  color: #909399;
  padding: 16px 0;
}
.cat-group {
  margin-bottom: 18px;
}
.cat-title {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 12px 0 6px;
}
.cat-label {
  font-size: 15px;
}
.cat-count {
  color: #909399;
  font-size: 13px;
  font-weight: 400;
}
.cand-card {
  margin-bottom: 10px;
}
.cand-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 6px;
}
.cand-id {
  font-family: monospace;
  color: #303133;
  font-weight: 600;
}
.cand-target {
  color: #606266;
  font-size: 13px;
  flex: 1;
}
.cand-summary {
  color: #303133;
  margin-bottom: 6px;
}
.diff-block {
  background: #f5f7fa;
  padding: 8px 12px;
  border-radius: 4px;
  font-size: 12px;
  line-height: 1.6;
  margin: 6px 0;
  overflow-x: auto;
}
.reviewer-note {
  margin-top: 8px;
  padding: 6px 10px;
  border-left: 3px solid var(--el-color-primary);
  background: var(--el-color-primary-light-9);
  font-size: 13px;
  white-space: pre-wrap;
}
.reviewer-label {
  font-weight: 600;
  color: var(--el-color-primary);
}
.original-collapse {
  margin-top: 6px;
  border-top: none;
}
.original-field {
  margin-bottom: 6px;
}
.original-label {
  margin-bottom: 2px;
}
.risk-line {
  color: #e6a23c;
  font-size: 12px;
  margin-top: 6px;
  display: flex;
  align-items: center;
  gap: 4px;
}
</style>
