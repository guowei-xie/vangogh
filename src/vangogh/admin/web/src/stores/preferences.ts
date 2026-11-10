import { defineStore } from 'pinia'

/**
 * 后台运营人员偏好：主题 / 密度 / 字号 / 侧栏折叠。
 *
 * - 仅持久化到 localStorage（key=`vangogh.prefs.v1`），与登录态分离。
 * - 由 App.vue 顶层 watchEffect 同步到 <html data-theme/density/fontsize>，
 *   全局 CSS token 通过这三个属性切换。
 */

export type ThemeMode = 'light' | 'dark' | 'system'
export type DensityMode = 'comfortable' | 'compact'
export type FontSize = 'sm' | 'md' | 'lg'

export interface PreferenceState {
  theme: ThemeMode
  density: DensityMode
  fontSize: FontSize
  sidebarCollapsed: boolean
}

const STORAGE_KEY = 'vangogh.prefs.v1'

const DEFAULTS: PreferenceState = {
  theme: 'system',
  density: 'comfortable',
  fontSize: 'md',
  sidebarCollapsed: false,
}

function loadFromStorage(): PreferenceState {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return { ...DEFAULTS }
    const parsed = JSON.parse(raw) as Partial<PreferenceState>
    return { ...DEFAULTS, ...parsed }
  } catch {
    return { ...DEFAULTS }
  }
}

function saveToStorage(state: PreferenceState) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(state))
  } catch {
    // 浏览器禁用 storage 时静默放弃
  }
}

export const usePreferencesStore = defineStore('preferences', {
  state: (): PreferenceState => loadFromStorage(),
  getters: {
    /** 实际生效的明/暗：system 时由 prefers-color-scheme 决定。 */
    resolvedTheme(state): 'light' | 'dark' {
      if (state.theme !== 'system') return state.theme
      if (typeof window !== 'undefined' && window.matchMedia) {
        return window.matchMedia('(prefers-color-scheme: dark)').matches
          ? 'dark'
          : 'light'
      }
      return 'light'
    },
  },
  actions: {
    setTheme(theme: ThemeMode) {
      if (this.theme === theme) return
      this.theme = theme
      this.persist()
    },
    setDensity(density: DensityMode) {
      if (this.density === density) return
      this.density = density
      this.persist()
    },
    setFontSize(fontSize: FontSize) {
      if (this.fontSize === fontSize) return
      this.fontSize = fontSize
      this.persist()
    },
    toggleSidebar() {
      this.sidebarCollapsed = !this.sidebarCollapsed
      this.persist()
    },
    setSidebarCollapsed(collapsed: boolean) {
      if (this.sidebarCollapsed === collapsed) return
      this.sidebarCollapsed = collapsed
      this.persist()
    },
    persist() {
      saveToStorage(this.$state)
    },
  },
})
