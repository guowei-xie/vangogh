import dayjs from 'dayjs'
import { computed, reactive, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import type { Granularity } from '../../api/analytics'

type RangePreset = 'today' | '7' | '30' | '90' | 'custom'
const FMT = 'YYYY-MM-DDTHH:mm:ss'

/** 本视角摆哪些筛选控件。与后端 Scope.ACCEPTS 同名，联调时对得上。 */
export type FilterKey = 'role_code' | 'app_code'

/** 筛选状态的形状。导出是为了让 LensToolbar 不必手抄一遍（抄的那份已经多带了
 *  一个它用不到的 tab 字段）。 */
export interface LensFilterState {
  preset: RangePreset
  range: [string, string] | null
  granularity: Granularity
  roleCode: string
  appCode: string
  tab: string
}

export interface LensFilterOptions {
  /** 本视角额外接受的筛选（时间窗与粒度是所有视角都有的）。 */
  accepts?: readonly FilterKey[]
  /** URL 没带 tab 时的落点。 */
  defaultTab: string
}

/**
 * 视角内共用的筛选状态，与 URL query 双向同步，让「近 90 天 + 某角色 + 周粒度」
 * 这样的视图能直接分享给同事。
 *
 * 与旧版 useAnalyticsFilters 的关键差异：**没有 source**。来源已经升格成视角
 * 本身（一个视角一个页面），因此不存在「切了来源但这个 Tab 不认」的情况——
 * 那正是旧版最让人困惑的地方。
 *
 * ``accepts`` 由各页面声明，与后端 ``Scope.ACCEPTS`` 是两处。这不靠人自觉：
 * 页面多传一个参数，后端的越界守卫会 400（不是静默忽略），第一次联调就会看到。
 * 反方向（后端新增维度而页面没摆控件）只表现为少一个筛选器，不会出错数。
 */
export function useLensFilters(opts: LensFilterOptions) {
  const route = useRoute()
  const router = useRouter()
  const accepts = opts.accepts ?? []

  const state: LensFilterState = reactive({
    preset: (route.query.preset as RangePreset) || '30',
    range: null as [string, string] | null,
    granularity: (route.query.granularity as Granularity) || 'day',
    roleCode: (route.query.role_code as string) || '',
    appCode: (route.query.app_code as string) || '',
    tab: (route.query.tab as string) || opts.defaultTab,
  })
  if (route.query.from && route.query.to) {
    state.range = [route.query.from as string, route.query.to as string]
    state.preset = 'custom'
  }

  const shows = (key: FilterKey) => accepts.includes(key)

  /** 以 range 为准，preset 只负责 radio 高亮——两个字段表示同一件事时，
   *  多出来的 "custom 但没选范围" 分支只有手拼 URL 才到得了，且会静默退回默认窗口。 */
  const window = computed<{ from: string; to: string }>(() => {
    if (state.range) return { from: state.range[0], to: state.range[1] }
    const now = dayjs()
    if (state.preset === 'today') {
      // 今日 00:00 → 此刻。恰好零点整打开时 from==to，后端会以 BAD_TIME_RANGE 拒绝，补 1 秒。
      const from = now.startOf('day')
      const to = now.isAfter(from) ? now : from.add(1, 'second')
      return { from: from.format(FMT), to: to.format(FMT) }
    }
    return {
      from: now.subtract(Number(state.preset) || 30, 'day').format(FMT),
      to: now.format(FMT),
    }
  })

  /**
   * 只下发本视角接受的参数。多传一个后端就会 400（UNSUPPORTED_FILTER）——
   * 那是刻意的：静默忽略正是旧版三处"筛选不生效"的成因。
   */
  const query = computed(() => ({
    ...window.value,
    granularity: state.granularity,
    ...(shows('role_code') && state.roleCode ? { role_code: state.roleCode } : {}),
    ...(shows('app_code') && state.appCode ? { app_code: state.appCode } : {}),
  }))

  function onPresetChange() {
    if (state.preset !== 'custom') state.range = null
  }

  function onRangeChange(v: [string, string] | null) {
    state.range = v
    state.preset = v ? 'custom' : '30'
  }

  // 筛选写回 URL；用 replace 避免把每次改筛选都塞进浏览器历史。
  watch(
    () => [state.preset, state.range, state.granularity, state.roleCode, state.appCode, state.tab],
    () => {
      router.replace({
        query: {
          tab: state.tab,
          preset: state.preset,
          granularity: state.granularity,
          ...(shows('role_code') && state.roleCode ? { role_code: state.roleCode } : {}),
          ...(shows('app_code') && state.appCode ? { app_code: state.appCode } : {}),
          ...(state.preset === 'custom' && state.range
            ? { from: state.range[0], to: state.range[1] }
            : {}),
        },
      })
    },
    { deep: true },
  )

  return { state, query, shows, onPresetChange, onRangeChange }
}
