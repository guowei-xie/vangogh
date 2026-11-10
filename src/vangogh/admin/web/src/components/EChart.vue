<template>
  <div ref="host" class="ht-echart" :style="{ height }" />
</template>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts/core'
import { BarChart, LineChart } from 'echarts/charts'
import {
  GridComponent,
  LegendComponent,
  MarkLineComponent,
  TooltipComponent,
} from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { EChartsOption } from 'echarts'

/**
 * 轻量 echarts 封装，写法对齐 CodeEditor.vue 包 monaco 的模式。
 *
 * - 按需注册图表与组件，避免整包 echarts 进 bundle
 * - 配色全部由 option 里的 CSS 变量决定（见 utils/chartTheme），主题切换只需
 *   重新 setOption，不必销毁重建
 * - ResizeObserver 处理容器尺寸变化（侧栏折叠、窗口缩放、tab 切换）
 */
// 只注册页面实际用到的类型：多注册一个就多进一份 bundle
echarts.use([
  LineChart,
  BarChart,
  TooltipComponent,
  LegendComponent,
  GridComponent,
  MarkLineComponent,
  CanvasRenderer,
])

const props = withDefaults(
  defineProps<{ option: EChartsOption; height?: string }>(),
  { height: '320px' },
)

const host = ref<HTMLDivElement | null>(null)

let chart: echarts.ECharts | null = null
let observer: ResizeObserver | null = null

function render() {
  // notMerge：series 数量随筛选条件变化，合并会残留上一次的系列
  chart?.setOption(props.option, true)
}

onMounted(() => {
  if (!host.value) return
  chart = echarts.init(host.value)
  render()
  observer = new ResizeObserver(() => chart?.resize())
  observer.observe(host.value)
})

onBeforeUnmount(() => {
  observer?.disconnect()
  observer = null
  chart?.dispose()
  chart = null
})

// option 由各 Tab 的 computed 产出，每次重算都是新对象——引用比较足够触发，
// deep 只会白跑一遍上千个数据点的遍历。明暗切换也走这里：chartTheme 读的是
// 偏好 store 的响应式 getter，主题一变 option 就重算成新配色。
watch(() => props.option, render)
</script>

<style scoped>
.ht-echart {
  width: 100%;
}
</style>
