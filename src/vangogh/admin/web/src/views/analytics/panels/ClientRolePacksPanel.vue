<template>
  <div>
    <el-row :gutter="16">
      <el-col :span="14">
        <PanelCard
          title="各角色包调用趋势"
          :state="seriesState"
          empty-text="所选时间窗内没有带角色的调用"
          @retry="$emit('retry')"
        >
          <template #extra>
            <span class="text-muted">竖虚线 = 角色包版本发布</span>
          </template>
          <EChart :option="callsOption" height="320px" />
        </PanelCard>
      </el-col>
      <el-col :span="10">
        <PanelCard
          title="各角色包活跃分析师"
          :state="seriesState"
          empty-text="所选时间窗内没有带角色的调用"
          @retry="$emit('retry')"
        >
          <EChart :option="usersOption" height="320px" />
        </PanelCard>
      </el-col>
    </el-row>

    <PanelCard
      title="角色包用量对比"
      :state="rankingState"
      empty-text="所选时间窗内没有带角色的调用"
      @retry="$emit('retry')"
    >
      <template #extra>
        <el-button link size="small" @click="onExport">导出 CSV</el-button>
      </template>
      <el-table :data="props.data?.ranking ?? []" size="small">
        <el-table-column label="角色包" min-width="200">
          <template #default="{ row }">
            <div class="row-line">
              <span>{{ row.role_name || row.role_code }}</span>
              <code class="code-inline text-muted">{{ row.role_code }}</code>
            </div>
          </template>
        </el-table-column>
        <el-table-column prop="calls" label="调用数" width="100" align="right" sortable>
          <template #default="{ row }">
            <router-link
              v-if="props.drill"
              class="drill-link"
              :to="auditLink({ ...props.drill, role_code: row.role_code })"
              title="查看该角色包在当前时间窗内的调用明细"
            >
              {{ row.calls }}
            </router-link>
            <span v-else>{{ row.calls }}</span>
          </template>
        </el-table-column>
        <el-table-column label="成功率" width="100" align="right">
          <template #default="{ row }">{{ formatPct(row.ok_rate) }}</template>
        </el-table-column>
        <el-table-column label="活跃 / 授权分析师" width="160" align="right">
          <template #default="{ row }">
            <span
              :class="{ 'warn-text': row.authorized_analysts > 0 && row.active_analysts === 0 }"
            >
              {{ row.active_analysts }} / {{ row.authorized_analysts }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="使用率" width="100" align="right">
          <template #default="{ row }">
            {{
              formatPct(
                row.authorized_analysts ? row.active_analysts / row.authorized_analysts : null,
              )
            }}
          </template>
        </el-table-column>
        <el-table-column label="平均耗时" width="110" align="right">
          <template #default="{ row }">
            {{ formatMs(row.avg_latency_ms) }}
          </template>
        </el-table-column>
      </el-table>
      <div class="panel-hint">
        「活跃 / 授权分析师」并排看：授权了但活跃为 0，说明角色包发出去没人用。
      </div>
      <!-- 这一行专治「角色包 Tab 的合计比概览的总调用少一截」的困惑。
           会话启动类工具不带角色上下文，本来就不该计入角色维度。 -->
      <div v-if="attributionHint" class="panel-hint">{{ attributionHint }}</div>
    </PanelCard>

    <PanelCard
      v-if="props.data?.releases?.length"
      title="窗口内的版本发布"
      :state="props.state"
      @retry="$emit('retry')"
    >
      <el-table :data="props.data?.releases ?? []" size="small">
        <el-table-column prop="role_code" label="角色包" min-width="180" />
        <el-table-column prop="version" label="版本" width="180" />
        <el-table-column label="发布时间" width="200">
          <template #default="{ row }">{{ formatDateTime(row.released_at) }}</template>
        </el-table-column>
      </el-table>
    </PanelCard>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'

import type { ClientRolePacksResp, ClientSummary } from '../../../api/analytics'
import EChart from '../../../components/EChart.vue'
import PanelCard from '../../../components/PanelCard.vue'
import { sectionStateOf, type PanelState } from '../../../composables/usePanelState'
import { exportCsv } from '../../../composables/useListView'
import { baseAxisOption, chartSplitColor } from '../../../utils/chartTheme'
import { auditLink, type AuditDrill } from '../../../utils/auditLink'
import { formatDate, formatDateTime, formatMs, formatNum, formatPct } from '../../../utils/format'

const props = defineProps<{
  data: ClientRolePacksResp | null
  state: PanelState
  /** 概览的汇总，用来解释「本表合计为什么比总调用少」 */
  summary?: ClientSummary | null
  drill: AuditDrill | null
}>()

defineEmits<{ retry: [] }>()

const seriesState = computed(() =>
  sectionStateOf(props.data, props.state, 'calls_series'),
)
const rankingState = computed(() => sectionStateOf(props.data, props.state, 'ranking'))

const attributionHint = computed(() => {
  const s = props.summary
  if (!s || !s.calls || !s.unattributed_calls) return ''
  const pct = formatPct(s.unattributed_calls / s.calls)
  return `本表只统计带角色上下文的调用；同期另有 ${formatNum(s.unattributed_calls)} 次（${pct}）会话启动类调用不带角色，不计入。`
})

/** 版本发布标记线：落到对应日期的分类刻度上，运营据此判断"新版本上线后用量怎么变"。 */
const releaseMarkLine = computed(() => {
  const releases = props.data?.releases ?? []
  if (!releases.length) return undefined
  return {
    silent: true,
    symbol: 'none',
    lineStyle: { type: 'dashed' as const, color: chartSplitColor() },
    // 标签压在底部：默认的顶部位置会盖住图例
    label: {
      position: 'insideEndBottom' as const,
      formatter: (p: { name?: string }) => p.name ?? '',
      fontSize: 10,
    },
    data: releases.map((r) => ({
      xAxis: r.released_at ? formatDate(r.released_at) : '',
      name: `${r.role_code} ${r.version}`,
    })),
  }
})

function laneSeries(
  rows: Array<Record<string, string | number>>,
  lanes: string[],
  withMark: boolean,
) {
  return lanes.map((lane, i) => ({
    name: lane,
    type: 'line' as const,
    smooth: true,
    data: rows.map((r) => Number(r[lane] ?? 0)),
    // markLine 挂在第一条系列上即可，挂多条会重复画同一批竖线
    ...(withMark && i === 0 && releaseMarkLine.value
      ? { markLine: releaseMarkLine.value }
      : {}),
  }))
}

const callsOption = computed(() => {
  const rows = props.data?.calls_series ?? []
  const lanes = props.data?.lanes ?? []
  return {
    ...baseAxisOption(rows.map((r) => String(r.bucket))),
    series: laneSeries(rows, lanes, true),
  }
})

const usersOption = computed(() => {
  const rows = props.data?.active_analysts_series ?? []
  const lanes = props.data?.lanes ?? []
  return {
    ...baseAxisOption(rows.map((r) => String(r.bucket))),
    series: laneSeries(rows, lanes, false),
  }
})

function onExport() {
  exportCsv('角色包用量.csv', props.data?.ranking ?? [], [
    { header: '角色包 code', value: (r) => r.role_code },
    { header: '角色包名称', value: (r) => r.role_name },
    { header: '调用数', value: (r) => r.calls },
    { header: '成功率', value: (r) => formatPct(r.ok_rate) },
    { header: '活跃分析师', value: (r) => r.active_analysts },
    { header: '授权分析师', value: (r) => r.authorized_analysts },
    { header: '平均耗时ms', value: (r) => r.avg_latency_ms },
  ])
}
</script>

<style scoped>
.row-line {
  display: flex;
  align-items: center;
  gap: var(--ht-space-2);
}
.warn-text {
  color: var(--ht-status-pending);
  font-weight: 600;
}
</style>
