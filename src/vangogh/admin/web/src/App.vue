<template>
  <router-view />
</template>

<script setup lang="ts">
import { onBeforeUnmount, watchEffect } from 'vue'
import { usePreferencesStore } from './stores/preferences'

const prefs = usePreferencesStore()

// 把偏好同步到 <html data-theme="" data-density="" data-fontsize="">，
// tokens.css 通过这三个属性切换全局变量。system 模式下监听 prefers-color-scheme 跟随。
function applyAttributes() {
  const root = document.documentElement
  root.setAttribute('data-theme', prefs.resolvedTheme)
  root.setAttribute('data-density', prefs.density)
  root.setAttribute('data-fontsize', prefs.fontSize)
}

watchEffect(applyAttributes)

let mql: MediaQueryList | null = null
const onSystemThemeChange = () => {
  if (prefs.theme === 'system') applyAttributes()
}
if (typeof window !== 'undefined' && window.matchMedia) {
  mql = window.matchMedia('(prefers-color-scheme: dark)')
  mql.addEventListener('change', onSystemThemeChange)
}

onBeforeUnmount(() => {
  if (mql) mql.removeEventListener('change', onSystemThemeChange)
})
</script>
