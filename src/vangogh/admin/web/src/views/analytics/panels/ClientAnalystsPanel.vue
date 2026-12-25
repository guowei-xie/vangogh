<template>
  <div>
    <el-row :gutter="16">
      <el-col :span="16">
        <PanelCard
          title="活跃与新增分析师"
          :state="seriesState"
          empty-text="所选时间窗内没有分析师调用记录"
          @retry="$emit('retry')"
        >
          <EChart :option="activeOption" height="300px" />
        </PanelCard>
      </el-col>
      <el-col :span="8">
        <!-- 固定窗口板块：留存看的是最近 4 周，与上方所选时间窗无关。
             旧版把这句话写成图表右上角一行小字，运营常常看不到。 -->
        <PanelCard
          title="周留存"
          :state="retentionState"
          fixed-note="固定看最近 4 周"
          empty-text="最近 4 周没有足够的活跃记录"
          @retry="$emit('retry')"
        >
          <EChart :option="retentionOption" height="300px" />
        </PanelCard>
      </el-col>
    </el-row>

    <el-row :gutter="16" class="tab-row">
      <el-col :span="14">
        <PanelCard
          title="用量排行"
          :state="topState"
          empty-text="所选时间窗内没有分析师调用记录"
          @retry="$emit('retry')"
        >
          <template #extra>
            <el-button link size="small" @click="exportTop">导出 CSV</el-button>
          </template>
          <el-table :data="props.data?.top ?? []" size="small" max-height="360">
            <el-table-column label="分析师" min-width="140">
              <template #default="{ row }">
                <router-link v-if="row.token_hash && drill" class="drill-link" :to="userLink(row)">
                  {{ row.user_label }}
                </router-link>
                <span v-else>{{ row.user_label }}</span>
              </template>
            </el-table-column>
            <el-table-column label="调用" width="80" align="right">
              <template #default="{ row }">
                <router-link
                  v-if="row.token_hash && drill"
                  class="drill-link"
                  :to="userLink(row)"
                  title="查看这位分析师在当前时间窗内的调用明细"
                >
                  {{ row.calls }}
                </router-link>
                <span v-else>{{ row.calls }}</span>
              </template>
            </el-table-column>
            <el-table-column label="成功率" width="86" align="right">
              <template #default="{ row }">{{ formatPct(row.ok_rate) }}</template>
            </el-table-column>
            <el-table-column label="角色包" min-width="180">
              <template #default="{ row }">
                <el-tag v-for="r in row.roles" :key="r" size="small" type="info" class="role-tag">
                  {{ r }}
                </el-tag>
                <span v-if="!row.roles.length" class="text-muted">—</span>
              </template>
            </el-table-column>
            <el-table-column label="最近活跃" width="160">
              <template #default="{ row }">{{ formatDateTime(row.last_active_at) }}</template>
            </el-table-column>
          </el-table>
        </PanelCard>
      </el-col>
      <el-col :span="10">
        <PanelCard
          title="闲置 Token"
          :state="idleState"
          fixed-note="固定看 30 天无调用的在用凭据"
          empty-text="没有闲置凭据"
          @retry="$emit('retry')"
        >
          <template #extra>
            <el-tag size="small" type="info" round>{{ data?.idle.length ?? 0 }}</el-tag>
          </template>
          <el-table :data="props.data?.idle ?? []" size="small" max-height="360">
            <el-table-column prop="user_label" label="分析师" min-width="140" />
            <el-table-column label="闲置" width="100" align="right">
              <template #default="{ row }">
                <el-tag v-if="row.idle_days === null" size="small" type="danger">从未使用</el-tag>
                <span v-else>{{ row.idle_days }} 天</span>
              </template>
            </el-table-column>
            <el-table-column label="到期" width="120">
              <template #default="{ row }">{{ formatDate(row.expires_at) }}</template>
            </el-table-column>
          </el-table>
        </PanelCard>
      </el-col>
    </el-row>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'

import type { ClientAnalystsResp, TopAnalyst } from '../../../api/analytics'
import { auditLink, type AuditDrill } from '../../../utils/auditLink'
import EChart from '../../../components/EChart.vue'
import PanelCard from '../../../components/PanelCard.vue'
import { exportCsv } from '../../../composables/useListView'
import { sectionStateOf } from '../../../composables/usePanelState'
import type { PanelState } from '../../../composables/usePanelState'
import { baseAxisOption, percentAxis, valueAxis } from '../../../utils/chartTheme'
import { formatDate, formatDateTime, formatPct } from '../../../utils/format'

const props = defineProps<{
  data: ClientAnalystsResp | null
  state: PanelState
  drill: AuditDrill | null
}>()

const userLink = (row: TopAnalyst) =>
  auditLink({ ...props.drill!, token_hash: row.token_hash ?? undefined })

defineEmits<{ retry: [] }>()

const sec = (key: string) => computed(() => sectionStateOf(props.data, props.state, key))

const seriesState = sec('series')
const retentionState = sec('retention')
const topState = sec('top')
const idleState = sec('idle')

const activeOption = computed(() => {
  const s = props.data?.series ?? []
  return {
    ...baseAxisOption(s.map((p) => p.bucket)),
    yAxis: [valueAxis('人数'), valueAxis('人均调用')],
    series: [
      {
        name: '活跃分析师',
        type: 'line' as const,
        smooth: true,
        data: s.map((p) => p.active_analysts),
      },
      { name: '新增分析师', type: 'bar' as const, data: s.map((p) => p.new_analysts) },
      {
        name: '人均调用',
        type: 'line' as const,
        yAxisIndex: 1,
        smooth: true,
        data: s.map((p) => p.calls_per_analyst),
      },
    ],
  }
})

const retentionOption = computed(() => {
  const r = props.data?.retention ?? []
  return {
    ...baseAxisOption(r.map((p) => p.week)),
    yAxis: [valueAxis('周活'), percentAxis()],
    series: [
      { name: '周活跃', type: 'bar' as const, data: r.map((p) => p.active_analysts) },
      {
        name: '周留存率',
        type: 'line' as const,
        yAxisIndex: 1,
        smooth: true,
        data: r.map((p) => p.retention_rate),
      },
    ],
  }
})

function exportTop() {
  exportCsv('分析师用量排行.csv', props.data?.top ?? [], [
    { header: '分析师', value: (r) => r.user_label },
    { header: '调用数', value: (r) => r.calls },
    { header: '成功率', value: (r) => formatPct(r.ok_rate) },
    { header: '角色包', value: (r) => r.roles.join(' / ') },
    { header: '首次使用', value: (r) => r.first_seen_at },
    { header: '最近活跃', value: (r) => r.last_active_at },
  ])
}
</script>

<style scoped>
.role-tag {
  margin-right: 4px;
}
</style>
