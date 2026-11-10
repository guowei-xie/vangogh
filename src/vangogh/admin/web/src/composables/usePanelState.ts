import { computed, ref, type Ref } from 'vue'

import { useAuthStore } from '../stores/auth'

/**
 * 板块的五种状态。
 *
 * 现状是四个分析 Tab 一个错误态都没有：`OverviewTab` 用 allSettled 把失败吞掉，
 * 接口 500 就是一张白图；`EChart` 也从不判断 series 是否为空，配合后端的空桶
 * 补零，窗口内零调用会画出一条完整的、贴着 0 的趋势线——与「有数据但确实是 0」
 * 在视觉上无法区分。
 *
 * 唯一做对了的是 `WorkbenchTab` 的 subOr：它把「加载失败」与「没权限」分开。
 * 这里把那个做法抽出来给所有板块用。
 */
export type PanelState = 'loading' | 'ok' | 'empty' | 'error' | 'forbidden'

/**
 * 单个板块的状态：父级不是 ok 就透传，否则按后端下发的 `meta.has_data[key]`
 * 二分出 ok / empty。
 *
 * 独立成函数是因为板块组件收到的是 props（`data` + `state`），拿不到 composable
 * 实例；页面自己则用 `panel.sectionState(key)`。两个入口、一份实现。
 */
export function sectionStateOf(
  resp: { meta?: { has_data?: Record<string, boolean> } } | null | undefined,
  parent: PanelState,
  key: string,
): PanelState {
  if (parent !== 'ok') return parent
  return resp?.meta?.has_data?.[key] ? 'ok' : 'empty'
}

export interface UsePanelStateOptions {
  /** 缺这个权限就不发请求，直接进 forbidden 态 */
  perm?: string
  /** 权限的中文名，用于「需 X 权限」文案 */
  permLabel?: string
}

export interface PanelStateApi<T> {
  data: Ref<T | null>
  state: Ref<PanelState>
  /** forbidden 态下显示的文案 */
  reason: Ref<string>
  load: (fetcher: () => Promise<T>) => Promise<void>
  /** 见 {@link sectionStateOf}。 */
  sectionState: (key: string) => PanelState
}

export function usePanelState<T>(options: UsePanelStateOptions = {}): PanelStateApi<T> {
  const auth = useAuthStore()
  const data = ref<T | null>(null) as Ref<T | null>
  const state = ref<PanelState>('loading')
  const reason = ref('')

  const allowed = computed(() => !options.perm || auth.hasPerm(options.perm))

  // 请求序号：连点 7 天 → 30 天 → 90 天会并发发出多个重聚合请求，谁先回来谁
  // 写入。丢弃过期响应，避免最终显示的不是当前筛选的结果。
  let seq = 0

  async function load(fetcher: () => Promise<T>) {
    if (!allowed.value) {
      state.value = 'forbidden'
      reason.value = `需${options.permLabel ?? options.perm}权限`
      return
    }
    const mine = ++seq
    state.value = 'loading'
    try {
      const result = await fetcher()
      if (mine !== seq) return
      data.value = result
      state.value = 'ok'
    } catch {
      if (mine !== seq) return
      state.value = 'error'
    }
  }

  const sectionState = (key: string): PanelState =>
    sectionStateOf(
      data.value as { meta?: { has_data?: Record<string, boolean> } } | null,
      state.value,
      key,
    )

  return { data, state, reason, load, sectionState }
}
