<template>
  <div>
    <div class="page-toolbar page-toolbar--actions-only">
      <div class="page-toolbar__actions">
        <el-radio-group v-model="preset" size="default" @change="reload">
          <el-radio-button label="7">7 天</el-radio-button>
          <el-radio-button label="30">30 天</el-radio-button>
          <el-radio-button label="90">90 天</el-radio-button>
        </el-radio-group>
        <el-select v-model="granularity" style="width: 92px" @change="reload">
          <el-option label="按天" value="day" />
          <el-option label="按周" value="week" />
        </el-select>
        <el-select v-model="actor" placeholder="全部操作人" clearable style="width: 180px" @change="reload">
          <el-option v-for="a in actors" :key="a.actor" :label="a.actor_display" :value="a.actor" />
        </el-select>
        <el-button :icon="Refresh" @click="reload">刷新</el-button>
      </div>
    </div>

    <StatCards v-if="panel.state.value === 'ok'" :items="cards" />

    <PanelCard
      title="运营动作趋势"
      :state="stateOf('series')"
      empty-text="所选时间窗内没有运营动作"
      @retry="reload"
    >
      <EChart :option="trendOption" height="280px" />
    </PanelCard>

    <el-row :gutter="16">
      <el-col :span="12">
        <PanelCard
          title="按动作类型"
          :state="stateOf('by_tool')"
          empty-text="所选时间窗内没有运营动作"
          @retry="reload"
        >
          <el-table :data="panel.data.value?.by_tool ?? []" size="small" max-height="320">
            <el-table-column prop="tool" label="动作" min-width="220">
              <template #default="{ row }">
                <code class="code-inline">{{ row.tool }}</code>
              </template>
            </el-table-column>
            <el-table-column prop="actions" label="次数" width="90" align="right" />
            <el-table-column label="成功率" width="90" align="right">
              <template #default="{ row }">{{ formatPct(row.ok_rate) }}</template>
            </el-table-column>
          </el-table>
        </PanelCard>
      </el-col>
      <el-col :span="12">
        <PanelCard
          title="按操作人"
          :state="stateOf('by_actor')"
          empty-text="所选时间窗内没有运营动作"
          @retry="reload"
        >
          <el-table :data="panel.data.value?.by_actor ?? []" size="small" max-height="320">
            <el-table-column prop="actor_display" label="操作人" min-width="200" />
            <el-table-column prop="actions" label="次数" width="90" align="right" />
          </el-table>
        </PanelCard>
      </el-col>
    </el-row>
  </div>
</template>

<script setup lang="ts">
/**
 * 运营动作概览。
 *
 * 这块以前挂在分析看板的「来源 = 后台运营动作」下，但它不是用量分析：
 * plugin_build 的次数不表达任何资源消耗，实体是运营账号而不是被服务的对象。
 * 审计中心本来就按行展示「谁做了什么」，这里只是把同一批行汇总一下。
 */
import { Refresh } from '@element-plus/icons-vue'
import dayjs from 'dayjs'
import { computed, ref, watch } from 'vue'

import { auditApi, type OpsSummaryResp } from '../../api/audit'
import EChart from '../../components/EChart.vue'
import PanelCard from '../../components/PanelCard.vue'
import StatCards, { type StatItem } from '../../components/StatCards.vue'
import { usePanelState, type PanelState } from '../../composables/usePanelState'
import { baseAxisOption, valueAxis } from '../../utils/chartTheme'
import { formatNum, formatPct } from '../../utils/format'

const preset = ref('30')
const granularity = ref<'day' | 'week'>('day')
const actor = ref('')

const panel = usePanelState<OpsSummaryResp>()

function reload() {
  const to = dayjs()
  void panel.load(() =>
    auditApi.summary({
      from: to.subtract(Number(preset.value), 'day').format('YYYY-MM-DDTHH:mm:ss'),
      to: to.format('YYYY-MM-DDTHH:mm:ss'),
      granularity: granularity.value,
      ...(actor.value ? { actor: actor.value } : {}),
    }),
  )
}

watch([preset, granularity, actor], reload, { immediate: true })

/** 操作人下拉的选项直接从结果里取——运营账号是个位数量级，不值得单开一个接口。 */
const actors = computed(() =>
  (panel.data.value?.by_actor ?? []).filter((a) => a.actor !== '(未记录)'),
)

const stateOf = (key: string) => panel.sectionState(key)

const cards = computed<StatItem[]>(() => {
  const s = panel.data.value?.summary
  if (!s) return []
  return [
    { label: '运营动作', value: formatNum(s.actions), sub: '窗口内累计' },
    {
      label: '活跃运营',
      value: formatNum(s.active_operators),
      hint: '有过后台操作的账号去重数。不记录操作人的历史行不计入。',
    },
  ]
})

const trendOption = computed(() => {
  const s = panel.data.value?.series ?? []
  return {
    ...baseAxisOption(s.map((p) => p.bucket)),
    yAxis: [valueAxis('动作')],
    series: [{ name: '运营动作', type: 'bar' as const, data: s.map((p) => p.actions) }],
  }
})
</script>
