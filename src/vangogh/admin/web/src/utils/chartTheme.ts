/**
 * 图表配色与通用 option 片段。
 *
 * 颜色一律从 styles/tokens.css 的 CSS 变量读取（--ht-chart-N / --ht-text-*），
 * 组件里不写死色值——后台有明暗双主题，硬编码颜色在暗色下会瞎。
 *
 * 读取按主题缓存：getComputedStyle 会触发样式解析，而一个 Tab 渲染下来要构造
 * 十几个 axis option，不缓存就是几十次强制 recalc。
 */

import { usePreferencesStore } from '../stores/preferences'

const PALETTE_SIZE = 8

interface Tokens {
  theme: string
  palette: string[]
  text: string
  split: string
}

let cache: Tokens | null = null

function read(): Tokens {
  // 走 store 的响应式 getter（而不是直接读 DOM）：调用方都是各 Tab 的 computed，
  // 这样明暗切换会让它们自动重算出新配色，而不是拿旧色值重新 setOption。
  const theme = usePreferencesStore().resolvedTheme
  if (cache?.theme === theme) return cache
  // 一次 getComputedStyle 取全部变量
  const cs = getComputedStyle(document.documentElement)
  const v = (name: string, fallback: string) => cs.getPropertyValue(name).trim() || fallback
  cache = {
    theme,
    palette: Array.from({ length: PALETTE_SIZE }, (_, i) => v(`--ht-chart-${i + 1}`, '#6366f1')),
    text: v('--ht-text-muted', '#64748b'),
    split: v('--ht-card-border', 'rgba(148,163,184,0.25)'),
  }
  return cache
}

/** 分类色板，按系列顺序取用；超过 8 个系列 echarts 自动循环。 */
function chartPalette(): string[] {
  return read().palette
}

function chartTextColor(): string {
  return read().text
}

export function chartSplitColor(): string {
  return read().split
}

/** 数值轴。折线/柱状/横向条形图共用，`name` 可选。 */
export function valueAxis(name?: string) {
  const { text, split } = read()
  return {
    type: 'value' as const,
    name,
    axisLabel: { color: text },
    splitLine: { lineStyle: { color: split } },
  }
}

/** 类目轴（横向图的 y 轴、纵向图的 x 轴）。 */
function categoryAxis(data: string[], fontSize?: number) {
  const { text, split } = read()
  return {
    type: 'category' as const,
    data,
    axisLabel: { color: text, ...(fontSize ? { fontSize } : {}) },
    axisLine: { lineStyle: { color: split } },
  }
}

/** 折线/柱状图共用的基底，各图表在此之上补 series。 */
export function baseAxisOption(categories: string[]) {
  return {
    color: chartPalette(),
    grid: { left: 8, right: 16, top: 32, bottom: 8, containLabel: true },
    tooltip: { trigger: 'axis' as const },
    legend: { top: 0, textStyle: { color: chartTextColor() } },
    xAxis: categoryAxis(categories),
    yAxis: valueAxis(),
  }
}

/** 百分比轴（成功率、留存率）。 */
export function percentAxis() {
  return {
    ...valueAxis(),
    min: 0,
    max: 1,
    axisLabel: {
      color: chartTextColor(),
      formatter: (v: number) => `${Math.round(v * 100)}%`,
    },
  }
}

/**
 * 横向条形图：类目在 y 轴、数值在 x 轴，与 baseAxisOption 的方向相反，
 * 与其继承再逐项覆盖，不如直接写全。
 *
 * 表热度与飞轮漏斗都用它——原先它私藏在 ContentTab 里，那两块拆到不同页面之后
 * 就必须共用一份，否则两张图的观感会各走各的。
 */
export function horizontalBar(
  labels: string[],
  values: number[],
  axisName: string,
  fontSize?: number,
) {
  const text = chartTextColor()
  return {
    color: chartPalette(),
    grid: { left: 8, right: 40, top: 16, bottom: 8, containLabel: true },
    tooltip: { trigger: 'item' as const },
    xAxis: valueAxis(axisName),
    yAxis: categoryAxis(labels, fontSize),
    series: [
      {
        type: 'bar' as const,
        data: values,
        label: { show: true, position: 'right' as const, color: text },
      },
    ],
  }
}
