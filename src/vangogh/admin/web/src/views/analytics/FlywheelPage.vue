<template>
  <div class="lens-page">
    <!-- 筛选条上只有时间窗与粒度。这一页读的是 feedback / materials / proposals
         三张表，不读审计表，来源与角色包对它毫无意义——旧版把它和吃来源的板块
         摆在同一屏、共用一个筛选条，运营自然会以为飞轮数字也被筛过了。 -->
    <LensToolbar
      :state="state"
      :shows="shows"
      :on-preset-change="onPresetChange"
      :on-range-change="onRangeChange"
      @refresh="reload"
    />

    <LensNotes :notes="panel.data.value?.meta.notes ?? []" />

    <StatCards v-if="panel.state.value === 'ok'" :items="cards" />

    <PanelCard
      title="反馈飞轮漏斗"
      :state="funnelState"
      fixed-note="按各环节自身创建时间统计"
      empty-text="所选时间窗内还没有反馈进入流程"
      @retry="reload"
    >
      <EChart :option="funnelOption" height="300px" />
    </PanelCard>
  </div>
</template>

<script setup lang="ts">
import { computed, watch } from 'vue'

import { analyticsApi, type FlywheelResp } from '../../api/analytics'
import EChart from '../../components/EChart.vue'
import LensNotes from '../../components/LensNotes.vue'
import PanelCard from '../../components/PanelCard.vue'
import StatCards, { type StatItem } from '../../components/StatCards.vue'
import { usePanelState, type PanelState } from '../../composables/usePanelState'
import { horizontalBar } from '../../utils/chartTheme'
import { formatNum, formatPct } from '../../utils/format'
import LensToolbar from './LensToolbar.vue'
import { useLensFilters } from './useLensFilters'

const { state, query, shows, onPresetChange, onRangeChange } = useLensFilters({
  defaultTab: 'flywheel',
})

const panel = usePanelState<FlywheelResp>()

function reload() {
  void panel.load(() => analyticsApi.flywheel(query.value))
}

watch(() => query.value, reload, { deep: true, immediate: true })

/** 漏斗恒返回 5 级，无数据时是 5 个 0——照画就是一张最像正常图表的无意义图。
 *  后端在计算时就判好了到底有没有数据，这里只是把它读出来。 */
const funnelState = computed(() => panel.sectionState('funnel'))

const cards = computed<StatItem[]>(() => {
  const f = panel.data.value?.funnel
  if (!f) return []
  return [
    { label: '反馈采纳率', value: formatPct(f.accept_rate), sub: '采纳 / 提交' },
    {
      label: '提案合入率',
      value: formatPct(f.merge_rate),
      sub: `拒绝 ${f.rejected_proposals} 条`,
    },
    {
      label: '平均合入时长',
      value: f.avg_merge_hours === null ? '—' : `${f.avg_merge_hours} h`,
      sub: '建单 → 合入',
      hint: '只统计窗口内已合入的提案',
    },
    { label: '合入资产', value: formatNum(f.merged), sub: '窗口内写回内容仓库' },
  ]
})

const funnelOption = computed(() => {
  // 漏斗从上往下收窄：echarts 类目轴自下而上排，倒序才符合阅读方向
  const stages = [...(panel.data.value?.funnel.stages ?? [])].reverse()
  return horizontalBar(
    stages.map((s) => s.stage),
    stages.map((s) => s.count),
    '数量',
  )
})
</script>

<style scoped>
</style>
