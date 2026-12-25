<template>
  <div class="stat-row">
    <el-card v-for="item in items" :key="item.label" shadow="never" class="stat-card">
      <div class="stat-top">
        <span class="stat-label">
          {{ item.label }}
          <el-tooltip v-if="item.hint" :content="item.hint" placement="top">
            <el-icon class="hint-icon"><InfoFilled /></el-icon>
          </el-tooltip>
        </span>
        <span v-if="item.delta != null" class="stat-delta" :class="deltaClass(item.delta)">
          {{ item.delta > 0 ? '+' : '' }}{{ item.delta }}%
        </span>
      </div>
      <div class="stat-value">{{ item.value }}</div>
      <div v-if="item.sub" class="stat-sub">{{ item.sub }}</div>
      <router-link v-if="item.to" :to="item.to" class="drill-link stat-link">
        {{ item.linkText || '查看明细' }} →
      </router-link>
    </el-card>
  </div>
</template>

<script setup lang="ts">
import { InfoFilled } from '@element-plus/icons-vue'
import type { RouteLocationRaw } from 'vue-router'

/** 运营分析各 Tab 复用的 KPI 卡片行；样式与 Dashboard 的 .kpi-card 保持一致观感。 */
export interface StatItem {
  label: string
  value: string | number
  sub?: string
  hint?: string
  /** 环比百分比；正数绿、负数红，null/undefined 不显示 */
  delta?: number | null
  /** 下钻链接（如跳到审计中心的调用明细）；不给就不显示 */
  to?: RouteLocationRaw
  linkText?: string
}

defineProps<{ items: StatItem[] }>()

function deltaClass(d: number) {
  return d > 0 ? 'stat-delta--up' : d < 0 ? 'stat-delta--down' : ''
}
</script>

<style scoped>
/* 尺寸与 Dashboard 的 .kpi-card 对齐：两处都是 KPI 卡，运营在首页和分析页
   看到的应该是同一种卡片，而不是两种大小。 */
.stat-row {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: var(--ht-space-4);
}
.stat-card {
  transition: transform 0.15s, box-shadow 0.2s;
}
.stat-card:hover {
  transform: translateY(-2px);
  box-shadow: var(--ht-shadow-card-hover);
}
.stat-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--ht-space-2);
  margin-bottom: var(--ht-space-2);
}
.stat-label {
  color: var(--ht-text-muted);
  font-size: var(--ht-font-size-xs);
  display: flex;
  align-items: center;
  gap: 4px;
}
.stat-delta {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 7px;
  border-radius: var(--ht-radius-pill);
  background: var(--ht-status-draft-bg);
  color: var(--ht-text-muted);
  white-space: nowrap;
}
.stat-delta--up {
  background: var(--ht-status-approved-bg);
  color: var(--ht-status-approved);
}
.stat-delta--down {
  background: var(--ht-status-rejected-bg);
  color: var(--ht-status-rejected);
}
.stat-value {
  font-size: 26px;
  font-weight: 700;
  color: var(--ht-text-strong);
}
.stat-sub {
  color: var(--ht-text-placeholder);
  font-size: var(--ht-font-size-xs);
  margin-top: 2px;
}
.stat-link {
  display: inline-block;
  margin-top: 4px;
  font-size: var(--ht-font-size-xs);
}
.hint-icon {
  font-size: 13px;
  color: var(--ht-text-placeholder);
}
</style>
