<template>
  <div>
    <StatCards v-if="state === 'ok'" :items="cards" />

    <el-row :gutter="16" class="tab-row">
      <el-col :span="16">
        <PanelCard
          title="调用量与活跃分析师"
          :state="seriesState"
          empty-text="所选时间窗内没有分析师调用记录"
          @retry="$emit('retry')"
        >
          <EChart :option="trendOption" height="300px" />
        </PanelCard>
      </el-col>
      <el-col :span="8">
        <PanelCard
          title="成功率与慢调用"
          :state="seriesState"
          hint="慢调用 = 单次耗时超过 5s"
          empty-text="所选时间窗内没有调用可评估"
          @retry="$emit('retry')"
        >
          <EChart :option="qualityOption" height="300px" />
        </PanelCard>
      </el-col>
    </el-row>

    <el-row :gutter="16" class="tab-row">
      <el-col :span="12">
        <PanelCard
          title="工具调用构成"
          :state="toolsState"
          empty-text="所选时间窗内没有工具调用"
          @retry="$emit('retry')"
        >
          <EChart :option="toolStackOption" height="300px" />
        </PanelCard>
      </el-col>
      <el-col :span="12">
        <PanelCard
          title="工具排行"
          :state="toolsState"
          empty-text="所选时间窗内没有工具调用"
          @retry="$emit('retry')"
        >
          <template #extra>
            <el-button link size="small" @click="exportTools">导出 CSV</el-button>
          </template>
          <el-table :data="tools?.ranking ?? []" size="small" max-height="300">
            <el-table-column prop="tool" label="工具" min-width="150" />
            <el-table-column label="调用" width="80" align="right">
              <template #default="{ row }">
                <router-link
                  v-if="drill"
                  class="drill-link"
                  :to="auditLink({ ...drill, tool: row.tool })"
                  title="查看该工具在当前时间窗内的调用明细"
                >
                  {{ row.calls }}
                </router-link>
                <span v-else>{{ row.calls }}</span>
              </template>
            </el-table-column>
            <el-table-column label="成功率" width="86" align="right">
              <template #default="{ row }">{{ formatPct(row.ok_rate) }}</template>
            </el-table-column>
            <el-table-column label="占比" width="76" align="right">
              <template #default="{ row }">{{ formatPct(row.share) }}</template>
            </el-table-column>
            <el-table-column label="平均耗时" width="90" align="right">
              <template #default="{ row }">
                {{ formatMs(row.avg_latency_ms) }}
              </template>
            </el-table-column>
          </el-table>
        </PanelCard>
      </el-col>
    </el-row>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'

import type { ClientOverviewResp, ClientToolsResp } from '../../../api/analytics'
import EChart from '../../../components/EChart.vue'
import PanelCard from '../../../components/PanelCard.vue'
import StatCards, { type StatItem } from '../../../components/StatCards.vue'
import { sectionStateOf, type PanelState } from '../../../composables/usePanelState'
import { exportCsv } from '../../../composables/useListView'
import { baseAxisOption, percentAxis, valueAxis } from '../../../utils/chartTheme'
import { auditLink, type AuditDrill } from '../../../utils/auditLink'
import { formatMs, formatNum, formatPct } from '../../../utils/format'

const props = defineProps<{
  overview: ClientOverviewResp | null
  tools: ClientToolsResp | null
  state: PanelState
  toolsState: PanelState
  drill: AuditDrill | null
}>()

defineEmits<{ retry: [] }>()

/** 板块级空态：后端在补零之前判定过 series 到底有没有数据。 */
const seriesState = computed(() => sectionStateOf(props.overview, props.state, 'series'))

const cards = computed<StatItem[]>(() => {
  const s = props.overview?.summary
  const drill = props.drill
  const c = props.overview?.compare
  if (!s) return []
  return [
    {
      label: '总调用',
      value: formatNum(s.calls),
      delta: c?.calls_delta_pct ?? null,
      sub: `上期 ${formatNum(c?.previous.calls)}`,
      ...(drill ? { to: auditLink(drill) } : {}),
    },
    {
      label: '活跃分析师',
      value: formatNum(s.active_analysts),
      delta: c?.active_analysts_delta_pct ?? null,
      sub: `人均 ${s.calls_per_analyst ?? '—'} 次`,
      hint: '当期对网关有过调用的分析师 token 去重数。一个 token 约等于一个人。',
    },
    {
      label: '成功率',
      value: formatPct(s.ok_rate),
      sub: `失败 ${formatNum(s.calls - s.ok_calls)} 次`,
      ...(drill && s.calls - s.ok_calls > 0
        ? { to: auditLink({ ...drill, ok: false }), linkText: '查看失败调用' }
        : {}),
    },
    {
      label: '平均耗时',
      value: formatMs(s.avg_latency_ms),
      sub: `最慢 ${formatMs(s.max_latency_ms)}`,
    },
    {
      label: '慢调用',
      value: formatNum(s.slow_calls),
      hint: '单次耗时超过 5s 的调用数',
      sub: `占比 ${formatPct(s.calls ? s.slow_calls / s.calls : null)}`,
      ...(drill && s.slow_calls > 0
        ? { to: auditLink({ ...drill, slow: true }), linkText: '查看慢调用' }
        : {}),
    },
    {
      label: '无角色调用',
      value: formatNum(s.unattributed_calls),
      hint:
        '会话启动类工具（list_role_packs / get_system_agent / 偏好类）的请求体里没有 role_code，' +
        '埋点也就没得填。角色包 Tab 的合计因此天然比总调用少这一截。',
      sub: `占比 ${formatPct(s.calls ? s.unattributed_calls / s.calls : null)}`,
    },
  ]
})

const buckets = computed(() => props.overview?.series.map((p) => p.bucket) ?? [])

const trendOption = computed(() => {
  const s = props.overview?.series ?? []
  return {
    ...baseAxisOption(buckets.value),
    yAxis: [valueAxis('调用'), valueAxis('分析师')],
    series: [
      { name: '调用量', type: 'bar' as const, data: s.map((p) => p.calls) },
      {
        name: '活跃分析师',
        type: 'line' as const,
        yAxisIndex: 1,
        smooth: true,
        data: s.map((p) => p.active_analysts),
      },
    ],
  }
})

const qualityOption = computed(() => {
  const s = props.overview?.series ?? []
  return {
    ...baseAxisOption(buckets.value),
    yAxis: [percentAxis(), valueAxis('慢调用')],
    series: [
      {
        name: '成功率',
        type: 'line' as const,
        smooth: true,
        data: s.map((p) => (p.calls ? p.ok_calls / p.calls : null)),
      },
      {
        name: '慢调用',
        type: 'bar' as const,
        yAxisIndex: 1,
        data: s.map((p) => p.slow_calls),
      },
    ],
  }
})

const toolStackOption = computed(() => {
  const lanes = props.tools?.lanes ?? []
  const rows = props.tools?.series ?? []
  return {
    ...baseAxisOption(rows.map((r) => String(r.bucket))),
    series: lanes.map((lane) => ({
      name: lane,
      type: 'bar' as const,
      stack: 'tools',
      data: rows.map((r) => Number(r[lane] ?? 0)),
    })),
  }
})

function exportTools() {
  exportCsv('工具调用排行.csv', props.tools?.ranking ?? [], [
    { header: '工具', value: (r) => r.tool },
    { header: '调用数', value: (r) => r.calls },
    { header: '成功数', value: (r) => r.ok_calls },
    { header: '成功率', value: (r) => formatPct(r.ok_rate) },
    { header: '平均耗时ms', value: (r) => r.avg_latency_ms },
  ])
}
</script>
