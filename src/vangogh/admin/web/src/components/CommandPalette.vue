<template>
  <el-dialog
    v-model="visible"
    :show-close="false"
    width="600"
    align-center
    class="cmd-palette"
    :modal-class="'cmd-palette-mask'"
    @opened="onOpened"
  >
    <template #header><span style="display: none" /></template>
    <div class="cmd-palette__box">
      <el-input
        ref="inputRef"
        v-model="keyword"
        placeholder="搜索页面，或 fb:123 / prop:456 / mat:789 / m:dau / sql:retention 直跳"
        :prefix-icon="Search"
        size="large"
        @keydown.up.prevent="cursorUp"
        @keydown.down.prevent="cursorDown"
        @keydown.enter.prevent="goSelected"
        @keydown.esc.prevent="visible = false"
      />
      <div class="cmd-palette__hint">
        <span><kbd>↑↓</kbd> 选择</span>
        <span><kbd>Enter</kbd> 跳转</span>
        <span><kbd>Esc</kbd> 关闭</span>
      </div>
      <div class="cmd-palette__list">
        <div v-if="parsedJump" class="cmd-palette__jump" @click="goJump">
          <el-icon><Position /></el-icon>
          <span>跳转到 <code>{{ parsedJump.label }}</code></span>
        </div>
        <div
          v-for="(item, idx) in results"
          :key="item.path"
          class="cmd-palette__item"
          :class="{ active: idx === cursor }"
          @mouseenter="cursor = idx"
          @click="goRoute(item)"
        >
          <div class="cmd-palette__item-label">{{ item.label }}</div>
          <div class="cmd-palette__item-path">{{ item.path }}</div>
        </div>
        <div v-if="results.length === 0 && !parsedJump" class="cmd-palette__empty">
          未匹配到结果。试试输入页面名或 fb:数字。
        </div>
      </div>
    </div>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Position, Search } from '@element-plus/icons-vue'
import Fuse from 'fuse.js'
import type { ElInput } from 'element-plus'
import { useAuthStore } from '../stores/auth'

interface PaletteItem {
  label: string
  path: string
}

const visible = defineModel<boolean>('visible', { default: false })

const router = useRouter()
const auth = useAuthStore()
const keyword = ref('')
const cursor = ref(0)
const inputRef = ref<InstanceType<typeof ElInput> | null>(null)

// 路由清单：从注册路由 meta.breadcrumb 派生显示名。
// menuKey 判据 = 「这是一个用户可以主动导航过去的页面」（/no-access 这类没有）；
// 再按 meta.perm 过滤，免得列出用户点进去只会吃一条「缺少访问权限」的条目。
const allItems = computed<PaletteItem[]>(() => {
  return router
    .getRoutes()
    .filter(
      (r) =>
        !!r.path &&
        r.children?.length === 0 &&
        r.meta?.breadcrumb &&
        r.meta?.menuKey &&
        (!r.meta?.perm || auth.hasPerm(r.meta.perm as string)),
    )
    .map((r) => {
      const segs = (r.meta?.breadcrumb as string[] | undefined) ?? []
      const label = segs.length ? segs.join(' / ') : r.path
      return { label, path: r.path }
    })
    // 过滤需要参数的路径（含 :id, :code, :name），命令面板里无法直接跳
    .filter((it) => !/:\w+/.test(it.path))
})

const fuse = computed(
  () =>
    new Fuse(allItems.value, {
      keys: ['label', 'path'],
      threshold: 0.4,
      ignoreLocation: true,
    }),
)

const results = computed<PaletteItem[]>(() => {
  if (!keyword.value.trim()) return allItems.value.slice(0, 12)
  return fuse.value.search(keyword.value).slice(0, 20).map((r) => r.item)
})

// 类型前缀直跳：fb:N 反馈，prop:N 提案，mat:N 素材
const parsedJump = computed<{ label: string; path: string } | null>(() => {
  const m = keyword.value.trim().match(/^(fb|prop|mat|metric|sql|wf|sp|method|rp):\s*(.+)$/i)
  if (!m) return null
  const kind = m[1].toLowerCase()
  const arg = m[2].trim()
  if (!arg) return null
  switch (kind) {
    case 'fb':
      return { label: `反馈 #${arg}`, path: `/feedback/${arg}` }
    case 'prop':
      return { label: `提案 #${arg}`, path: `/change-proposals/${arg}` }
    case 'mat':
      return { label: `素材 #${arg}`, path: `/feedback-materials/${arg}` }
    case 'rp':
      return { label: `角色包 ${arg}`, path: `/role-packs/${arg}` }
    default:
      return null
  }
})

watch(visible, (v) => {
  if (v) {
    keyword.value = ''
    cursor.value = 0
  }
})

watch(results, () => {
  cursor.value = 0
})

function cursorUp() {
  if (results.value.length === 0) return
  cursor.value = (cursor.value - 1 + results.value.length) % results.value.length
}
function cursorDown() {
  if (results.value.length === 0) return
  cursor.value = (cursor.value + 1) % results.value.length
}

function goRoute(item: PaletteItem) {
  visible.value = false
  void router.push(item.path)
}

function goJump() {
  if (!parsedJump.value) return
  visible.value = false
  void router.push(parsedJump.value.path)
}

function goSelected() {
  if (parsedJump.value) return goJump()
  const item = results.value[cursor.value]
  if (item) goRoute(item)
}

function onOpened() {
  void nextTick(() => {
    const el = inputRef.value as unknown as { focus?: () => void } | null
    el?.focus?.()
  })
}
</script>

<style scoped>
.cmd-palette :deep(.el-dialog) {
  background: transparent;
  box-shadow: none;
  border: 0;
}
.cmd-palette :deep(.el-dialog__header) {
  display: none;
}
.cmd-palette :deep(.el-dialog__body) {
  padding: 0;
}
.cmd-palette__box {
  background: var(--ht-card-bg);
  border: 1px solid var(--ht-card-border);
  border-radius: var(--ht-radius-lg);
  box-shadow: var(--ht-shadow-lg);
  overflow: hidden;
}
.cmd-palette__hint {
  display: flex;
  gap: var(--ht-space-3);
  padding: 6px var(--ht-space-3);
  font-size: var(--ht-font-size-xs);
  color: var(--ht-text-muted);
  border-bottom: 1px solid var(--ht-card-border);
}
.cmd-palette__hint kbd {
  background: var(--el-fill-color);
  border: 1px solid var(--ht-card-border);
  border-radius: 3px;
  padding: 0 4px;
  font-family: var(--ht-font-mono);
  font-size: 11px;
  margin-right: 2px;
}
.cmd-palette__list {
  max-height: 360px;
  overflow-y: auto;
}
.cmd-palette__jump {
  display: flex;
  align-items: center;
  gap: var(--ht-space-2);
  padding: var(--ht-space-2) var(--ht-space-3);
  background: var(--ht-status-primary-bg);
  color: var(--ht-status-primary);
  cursor: pointer;
  font-size: var(--ht-font-size-sm);
}
.cmd-palette__item {
  padding: 8px var(--ht-space-3);
  cursor: pointer;
  border-bottom: 1px solid var(--ht-card-border);
}
.cmd-palette__item.active {
  background: var(--el-fill-color-light);
}
.cmd-palette__item:last-child {
  border-bottom: 0;
}
.cmd-palette__item-label {
  color: var(--ht-text-strong);
  font-size: var(--ht-font-size-sm);
}
.cmd-palette__item-path {
  color: var(--ht-text-muted);
  font-size: var(--ht-font-size-xs);
  font-family: var(--ht-font-mono);
}
.cmd-palette__empty {
  padding: var(--ht-space-5);
  text-align: center;
  color: var(--ht-text-muted);
  font-size: var(--ht-font-size-sm);
}
</style>
