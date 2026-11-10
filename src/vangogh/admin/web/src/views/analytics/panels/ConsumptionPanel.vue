<template>
  <div>
    <el-row :gutter="16">
      <el-col :span="12">
        <PanelCard
          title="业务表热度"
          :state="panelState('table_hotness')"
          :empty-text="`所选时间窗内${subjectLabel}没有取数记录`"
          @retry="$emit('retry')"
        >
          <template #extra>
            <el-button link size="small" @click="exportTables">导出 CSV</el-button>
          </template>
          <EChart :option="tableOption" height="320px" />
        </PanelCard>
      </el-col>
      <el-col :span="12">
        <PanelCard
          title="SQL 模板用量"
          :state="panelState('template_usage')"
          :empty-text="`所选时间窗内${subjectLabel}没有用模板取数`"
          @retry="$emit('retry')"
        >
          <el-table :data="props.data?.template_usage ?? []" size="small" max-height="320">
            <el-table-column prop="template_code" label="模板" min-width="220">
              <template #default="{ row }">
                <code class="code-inline">{{ row.template_code }}</code>
              </template>
            </el-table-column>
            <el-table-column prop="calls" label="调用" width="80" align="right" />
            <el-table-column label="成功率" width="86" align="right">
              <template #default="{ row }">
                {{ formatPct(row.calls ? row.ok_calls / row.calls : null) }}
              </template>
            </el-table-column>
            <el-table-column label="平均耗时" width="100" align="right">
              <template #default="{ row }">
                {{ formatMs(row.avg_latency_ms) }}
              </template>
            </el-table-column>
          </el-table>
        </PanelCard>
      </el-col>
    </el-row>

    <PanelCard
      title="错误码分布"
      :state="panelState('errors')"
      :empty-text="`所选时间窗内${subjectLabel}没有失败调用`"
      @retry="$emit('retry')"
    >
      <el-table :data="props.data?.errors ?? []" size="small" max-height="280">
        <el-table-column prop="err_code" label="错误码" min-width="200">
          <template #default="{ row }">
            <code class="code-inline">{{ row.err_code }}</code>
          </template>
        </el-table-column>
        <el-table-column prop="count" label="次数" width="90" align="right" />
        <!-- 同一列在两个视角下是两种东西：client 下是「人」，data_app 下是
             API Key。列名跟着视角走，不再用一个含糊的「影响用户」糊过去。 -->
        <el-table-column prop="affected_users" :label="affectedLabel" width="120" align="right" />
      </el-table>
    </PanelCard>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'

import type { ConsumptionResp } from '../../../api/analytics'
import EChart from '../../../components/EChart.vue'
import PanelCard from '../../../components/PanelCard.vue'
import { exportCsv } from '../../../composables/useListView'
import { sectionStateOf, type PanelState } from '../../../composables/usePanelState'
import { horizontalBar } from '../../../utils/chartTheme'
import { formatMs, formatPct } from '../../../utils/format'

const props = defineProps<{
  data: ConsumptionResp | null
  state: PanelState
  /** 本板块挂在哪个视角下——决定「影响谁」这一列叫什么。 */
  lens: 'client' | 'data_app'
}>()

defineEmits<{ retry: [] }>()

const subjectLabel = computed(() => (props.lens === 'client' ? '分析师' : '对外应用'))
const affectedLabel = computed(() =>
  props.lens === 'client' ? '影响分析师' : '影响 API Key',
)

const panelState = (key: string) => sectionStateOf(props.data, props.state, key)

const tableOption = computed(() => {
  const rows = [...(props.data?.table_hotness ?? [])].reverse()
  return horizontalBar(
    rows.map((r) => r.table_name),
    rows.map((r) => r.calls),
    '调用',
    11,
  )
})

function exportTables() {
  exportCsv('业务表热度.csv', props.data?.table_hotness ?? [], [
    { header: '表名', value: (r) => r.table_name },
    { header: '调用数', value: (r) => r.calls },
    { header: '成功数', value: (r) => r.ok_calls },
  ])
}
</script>
