<template>
  <PanelCard
    :title="`近 ${days} 天用量`"
    :state="panelState"
    :reason="panel.reason.value"
    :empty-text="`最近 ${days} 天这个应用没有调用记录`"
    @retry="reload"
  >
    <template #extra>
      <el-radio-group v-model="days" size="small" @change="reload">
        <el-radio-button :value="7">7 天</el-radio-button>
        <el-radio-button :value="30">30 天</el-radio-button>
        <el-radio-button :value="90">90 天</el-radio-button>
      </el-radio-group>
      <router-link class="link" :to="`/analytics/data-apps?app_code=${appCode}`">
        在用量分析中打开 →
      </router-link>
    </template>

    <StatCards :items="cards" />

    <el-table :data="panel.data.value?.series ?? []" size="small" max-height="280" style="margin-top: 12px">
      <el-table-column prop="bucket" label="日期" width="120" />
      <el-table-column prop="query_calls" label="取数调用" width="100" align="right" />
      <el-table-column prop="calls" label="总调用" width="90" align="right" />
      <el-table-column label="成功" width="90" align="right">
        <template #default="{ row }">{{ row.ok_calls }}</template>
      </el-table-column>
      <el-table-column label="返回行数" width="110" align="right">
        <template #default="{ row }">{{ formatNum(row.rows_returned) }}</template>
      </el-table-column>
      <el-table-column label="平均耗时" width="110" align="right">
        <template #default="{ row }">
          {{ formatMs(row.avg_latency_ms) }}
        </template>
      </el-table-column>
    </el-table>
  </PanelCard>
</template>

<script setup lang="ts">
/**
 * 单应用用量。与「数据应用用量」视角**共用同一份聚合**——此前详情页另有一套
 * data_app_svc.aggregate_stats：不补零、没有时间窗守卫、指标更少，于是同一个
 * 应用在两个入口能看到对不上的数字。
 */
import dayjs from 'dayjs'
import { computed, ref, watch } from 'vue'

import { analyticsApi, type DataAppOverviewResp } from '../../../api/analytics'
import PanelCard from '../../../components/PanelCard.vue'
import StatCards, { type StatItem } from '../../../components/StatCards.vue'
import { usePanelState, type PanelState } from '../../../composables/usePanelState'
import { formatMs, formatNum, formatPct } from '../../../utils/format'

const props = defineProps<{ appCode: string }>()

const days = ref(30)
const panel = usePanelState<DataAppOverviewResp>({
  perm: 'data_apps.read',
  permLabel: '数据应用查看',
})

function reload() {
  const to = dayjs()
  void panel.load(() =>
    analyticsApi.dataApps.overview({
      app_code: props.appCode,
      from: to.subtract(days.value, 'day').format('YYYY-MM-DDTHH:mm:ss'),
      to: to.format('YYYY-MM-DDTHH:mm:ss'),
      granularity: 'day',
    }),
  )
}

watch(() => props.appCode, reload, { immediate: true })

const panelState = computed(() => panel.sectionState('series'))

const cards = computed<StatItem[]>(() => {
  const s = panel.data.value?.summary
  if (!s) return []
  return [
    {
      label: '取数调用',
      value: formatNum(s.query_calls),
      sub: `元数据 ${formatNum(s.meta_calls)}`,
      hint: '真正用掉业务库资源的接口（api.query / api.run_template）',
    },
    { label: '成功率', value: formatPct(s.ok_rate), sub: `失败 ${s.calls - s.ok_calls} 次` },
    { label: '返回总行数', value: formatNum(s.rows_returned) },
    {
      label: '活跃 API Key',
      value: formatNum(s.active_api_keys),
      hint: '这不是人：一把 Key 背后可能是一个定时任务，也可能是多个消费方',
    },
  ]
})
</script>

<style scoped>
.link {
  margin-left: 12px;
  font-size: 13px;
}
</style>
