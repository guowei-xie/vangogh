<template>
  <div class="lens-page">
    <!-- 注意这条筛选条上**没有角色包下拉**。对外应用不走角色包授权，它的权限
         来自应用自身的表/模板白名单；摆一个角色下拉只会让人以为能按角色筛。 -->
    <LensToolbar
      :state="state"
      :shows="shows"
      :on-preset-change="onPresetChange"
      :on-range-change="onRangeChange"
      :data-apps="apps ?? []"
      @refresh="reload"
    />

    <LensNotes :notes="notes" />

    <el-tabs v-model="state.tab" class="lens-tabs">
      <el-tab-pane label="概览" name="overview" lazy>
        <StatCards v-if="overview.state.value === 'ok'" :items="cards" />

        <el-row :gutter="16" class="tab-row">
          <el-col :span="14">
            <PanelCard
              title="调用量与活跃应用"
              :state="seriesState"
              :reason="overview.reason.value"
              empty-text="所选时间窗内没有对外应用调用"
              @retry="reload"
            >
              <EChart :option="trendOption" height="300px" />
            </PanelCard>
          </el-col>
          <el-col :span="10">
            <PanelCard
              title="取数 / 元数据构成"
              :state="seriesState"
              :reason="overview.reason.value"
              hint="元数据接口的埋点晚于取数接口，启用日之前「元数据调用」恒为 0"
              empty-text="所选时间窗内没有对外应用调用"
              @retry="reload"
            >
              <EChart :option="splitOption" height="300px" />
            </PanelCard>
          </el-col>
        </el-row>

        <PanelCard
          title="应用用量排行"
          :state="rankingState"
          :reason="overview.reason.value"
          empty-text="所选时间窗内没有应用发起过调用"
          @retry="reload"
        >
          <template #extra>
            <el-button link size="small" @click="exportApps">导出 CSV</el-button>
          </template>
          <el-table :data="overview.data.value?.ranking ?? []" size="small">
            <el-table-column label="应用" min-width="200">
              <template #default="{ row }">
                <div class="row-line">
                  <router-link class="link" :to="`/data-apps/${row.app_id}`">
                    {{ row.app_name || row.app_code }}
                  </router-link>
                  <code class="code-inline text-muted">{{ row.app_code }}</code>
                </div>
              </template>
            </el-table-column>
            <el-table-column prop="query_calls" label="取数调用" width="100" align="right" sortable />
            <el-table-column prop="calls" label="总调用" width="90" align="right" />
            <el-table-column label="成功率" width="90" align="right">
              <template #default="{ row }">{{ formatPct(row.ok_rate) }}</template>
            </el-table-column>
            <el-table-column label="活跃 Key" width="100" align="right">
              <template #default="{ row }">{{ row.active_api_keys }}</template>
            </el-table-column>
            <el-table-column label="返回行数" width="110" align="right">
              <template #default="{ row }">{{ formatNum(row.rows_returned) }}</template>
            </el-table-column>
            <el-table-column label="平均耗时" width="100" align="right">
              <template #default="{ row }">
                {{ formatMs(row.avg_latency_ms) }}
              </template>
            </el-table-column>
            <el-table-column label="最近调用" width="160">
              <template #default="{ row }">{{ formatDateTime(row.last_called_at) }}</template>
            </el-table-column>
          </el-table>
        </PanelCard>
      </el-tab-pane>

      <el-tab-pane label="接口构成" name="endpoints" lazy>
        <PanelCard
          title="接口调用构成"
          :state="endpointsState"
          :reason="endpoints.reason.value"
          hint="对外链路的工具名自成 api.* 空间，与客户端 MCP 工具名不可跨视角比较"
          empty-text="所选时间窗内没有对外应用调用"
          @retry="reload"
        >
          <el-table :data="endpoints.data.value?.ranking ?? []" size="small">
            <el-table-column prop="tool" label="接口" min-width="200">
              <template #default="{ row }">
                <code class="code-inline">{{ row.tool }}</code>
                <el-tag size="small" :type="row.kind === 'query' ? 'success' : 'info'" class="kind-tag">
                  {{ row.kind === 'query' ? '取数' : '元数据' }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="calls" label="调用" width="90" align="right" />
            <el-table-column label="成功率" width="90" align="right">
              <template #default="{ row }">{{ formatPct(row.ok_rate) }}</template>
            </el-table-column>
            <el-table-column label="占比" width="90" align="right">
              <template #default="{ row }">{{ formatPct(row.share) }}</template>
            </el-table-column>
            <el-table-column label="平均耗时" width="100" align="right">
              <template #default="{ row }">
                {{ formatMs(row.avg_latency_ms) }}
              </template>
            </el-table-column>
          </el-table>
        </PanelCard>
      </el-tab-pane>

      <el-tab-pane label="内容消费" name="content" lazy>
        <ConsumptionPanel
          :data="content.data.value"
          :state="content.state.value"
          lens="data_app"
          @retry="reload"
        />
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'

import {
  analyticsApi,
  type ConsumptionResp,
  type DataAppQuery,
  type DataAppEndpointsResp,
  type DataAppOverviewResp,
} from '../../api/analytics'
import { dataAppsApi, type DataAppListItem } from '../../api/dataApps'
import EChart from '../../components/EChart.vue'
import LensNotes from '../../components/LensNotes.vue'
import PanelCard from '../../components/PanelCard.vue'
import StatCards, { type StatItem } from '../../components/StatCards.vue'
import { exportCsv } from '../../composables/useListView'
import { usePanelState, type PanelState } from '../../composables/usePanelState'
import { useAuthStore } from '../../stores/auth'
import { baseAxisOption, valueAxis } from '../../utils/chartTheme'
import { formatDateTime, formatMs, formatNum, formatPct } from '../../utils/format'
import ConsumptionPanel from './panels/ConsumptionPanel.vue'
import LensToolbar from './LensToolbar.vue'
import { useLensFilters } from './useLensFilters'

const { state, query, shows, onPresetChange, onRangeChange } = useLensFilters({
  accepts: ['app_code'],
  defaultTab: 'overview',
})

const auth = useAuthStore()
const apps = ref<DataAppListItem[] | null>(null)

onMounted(async () => {
  if (!auth.hasPerm('data_apps.read')) return
  try {
    apps.value = await dataAppsApi.list()
  } catch {
    apps.value = null
  }
})

const overview = usePanelState<DataAppOverviewResp>({
  perm: 'data_apps.read',
  permLabel: '数据应用查看',
})
const endpoints = usePanelState<DataAppEndpointsResp>({
  perm: 'data_apps.read',
  permLabel: '数据应用查看',
})
const content = usePanelState<ConsumptionResp>({
  perm: 'data_apps.read',
  permLabel: '数据应用查看',
})

const LOADERS: Record<string, (q: DataAppQuery) => Promise<unknown>> = {
  overview: (q) => overview.load(() => analyticsApi.dataApps.overview(q)),
  endpoints: (q) => endpoints.load(() => analyticsApi.dataApps.endpoints(q)),
  content: (q) => content.load(() => analyticsApi.dataApps.content(q)),
}

// 见 ClientLensPage 的同名注释：已拉过的 (tab, 筛选) 组合不重拉。
const loaded = new Map<string, string>()
const filterKey = computed(() => JSON.stringify(query.value))

async function loadTab(tab: string) {
  if (loaded.get(tab) === filterKey.value) return
  loaded.set(tab, filterKey.value)
  await LOADERS[tab]?.(query.value)
}

function reload() {
  loaded.clear()
  void loadTab(state.tab)
}

watch([filterKey, () => state.tab], () => void loadTab(state.tab), { immediate: true })

const panels = [overview, endpoints, content]
const notes = computed(() => panels.find((p) => p.data.value)?.data.value?.meta.notes ?? [])

const seriesState = computed(() => overview.sectionState('series'))
const rankingState = computed(() => overview.sectionState('ranking'))
const endpointsState = computed(() => endpoints.sectionState('ranking'))

const cards = computed<StatItem[]>(() => {
  const s = overview.data.value?.summary
  if (!s) return []
  return [
    {
      label: '取数调用',
      value: formatNum(s.query_calls),
      hint: '真正用掉业务库资源的接口（api.query / api.run_template）。主口径看这个。',
      sub: `元数据调用 ${formatNum(s.meta_calls)}`,
    },
    {
      label: '活跃应用',
      value: formatNum(s.active_apps),
      sub: `应用均 ${s.calls_per_app ?? '—'} 次`,
      hint: '当期有过调用的对外应用去重数',
    },
    {
      label: '活跃 API Key',
      value: formatNum(s.active_api_keys),
      hint:
        '**这不是人**。一个应用可签发多把 Key，一把 Key 背后可能只是一个定时任务。' +
        '需要人级归因请让对接方按用途拆 Key。',
    },
    {
      label: '成功率',
      value: formatPct(s.ok_rate),
      sub: `失败 ${formatNum(s.calls - s.ok_calls)} 次`,
    },
    {
      label: '平均耗时',
      value: formatMs(s.avg_latency_ms),
      sub: `最慢 ${formatMs(s.max_latency_ms)}`,
    },
    { label: '返回行数', value: formatNum(s.rows_returned), sub: '窗口内累计' },
  ]
})

const buckets = computed(() => overview.data.value?.series.map((p) => p.bucket) ?? [])

const trendOption = computed(() => {
  const s = overview.data.value?.series ?? []
  return {
    ...baseAxisOption(buckets.value),
    yAxis: [valueAxis('调用'), valueAxis('应用')],
    series: [
      { name: '取数调用', type: 'bar' as const, data: s.map((p) => p.query_calls) },
      {
        name: '活跃应用',
        type: 'line' as const,
        yAxisIndex: 1,
        smooth: true,
        data: s.map((p) => p.active_apps),
      },
    ],
  }
})

const splitOption = computed(() => {
  const s = overview.data.value?.series ?? []
  return {
    ...baseAxisOption(buckets.value),
    yAxis: [valueAxis('调用')],
    series: [
      { name: '取数', type: 'bar' as const, stack: 'kind', data: s.map((p) => p.query_calls) },
      { name: '元数据', type: 'bar' as const, stack: 'kind', data: s.map((p) => p.meta_calls) },
    ],
  }
})

function exportApps() {
  exportCsv('应用用量排行.csv', overview.data.value?.ranking ?? [], [
    { header: '应用 code', value: (r) => r.app_code },
    { header: '应用名称', value: (r) => r.app_name },
    { header: '取数调用', value: (r) => r.query_calls },
    { header: '总调用', value: (r) => r.calls },
    { header: '成功率', value: (r) => formatPct(r.ok_rate) },
    { header: '活跃 Key', value: (r) => r.active_api_keys },
    { header: '返回行数', value: (r) => r.rows_returned },
    { header: '最近调用', value: (r) => r.last_called_at },
  ])
}
</script>

<style scoped>
.lens-tabs {
  margin-top: 4px;
}
.row-line {
  display: flex;
  align-items: center;
  gap: 8px;
}
.kind-tag {
  margin-left: 6px;
}
</style>
