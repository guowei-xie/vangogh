<template>
  <el-container class="layout">
    <el-aside :width="asideWidth" class="aside" :class="{ collapsed }">
      <div class="logo" :class="{ 'logo--mini': collapsed }">
        <BrandMark />
        <span v-if="!collapsed" class="logo-text">VAN GOGH</span>
      </div>
      <div class="aside-nav">
        <el-menu
          :default-active="activeMenu"
          :collapse="collapsed"
          :collapse-transition="false"
          :router="true"
        >
          <el-menu-item v-if="auth.hasPerm('analytics.read')" index="/dashboard">
            <el-icon><Odometer /></el-icon>
            <template #title>工作台</template>
          </el-menu-item>

          <!-- 一个视角一项。它们不是同一份数据的四种筛法，是三种不同的业务
               对象：人 / 应用 / 内容流转。 -->
          <el-menu-item-group v-if="auth.hasPerm('analytics.read')" title="运营分析">
            <el-menu-item index="/analytics/client">
              <el-icon><User /></el-icon>
              <template #title>分析师使用</template>
            </el-menu-item>
            <el-menu-item v-if="auth.hasPerm('data_apps.read')" index="/analytics/data-apps">
              <el-icon><Connection /></el-icon>
              <template #title>数据应用用量</template>
            </el-menu-item>
            <el-menu-item index="/analytics/flywheel">
              <el-icon><Refresh /></el-icon>
              <template #title>内容与飞轮</template>
            </el-menu-item>
          </el-menu-item-group>

          <el-menu-item-group v-if="auth.hasAnyPerm(['tokens.read', 'role_packs.read', 'system_agents.read', 'data_apps.read'])" title="访问治理">
            <el-menu-item v-if="auth.hasPerm('tokens.read')" index="/tokens">
              <el-icon><Key /></el-icon>
              <template #title>Token 管理</template>
            </el-menu-item>
            <el-menu-item v-if="auth.hasPerm('data_apps.read')" index="/data-apps">
              <el-icon><Link /></el-icon>
              <template #title>数据应用</template>
            </el-menu-item>
            <el-menu-item v-if="auth.hasPerm('role_packs.read')" index="/role-packs">
              <el-icon><Files /></el-icon>
              <template #title>角色包编排</template>
            </el-menu-item>
            <el-menu-item v-if="auth.hasPerm('system_agents.read')" index="/system-agents">
              <el-icon><Avatar /></el-icon>
              <template #title>全局 Agent</template>
            </el-menu-item>
          </el-menu-item-group>

          <el-menu-item-group v-if="auth.hasAnyPerm(['asset_graph.read', 'tables.read', 'content_assets.read', 'data_sources.read'])" title="内容资产">
            <el-menu-item v-if="auth.hasPerm('asset_graph.read')" index="/asset-graph">
              <el-icon><MapLocation /></el-icon>
              <template #title>资产全景</template>
            </el-menu-item>
            <el-menu-item v-if="auth.hasPerm('tables.read')" index="/tables">
              <el-icon><Grid /></el-icon>
              <template #title>表元数据</template>
            </el-menu-item>
            <el-menu-item v-if="auth.hasPerm('data_sources.read')" index="/data-sources">
              <el-icon><Position /></el-icon>
              <template #title>远程数据源</template>
            </el-menu-item>
            <el-menu-item v-if="auth.hasPerm('content_assets.read')" index="/content/metrics">
              <el-icon><DataLine /></el-icon>
              <template #title>指标</template>
            </el-menu-item>
            <el-menu-item v-if="auth.hasPerm('content_assets.read')" index="/content/sql-templates">
              <el-icon><Document /></el-icon>
              <template #title>SQL 模板</template>
            </el-menu-item>
            <el-menu-item v-if="auth.hasPerm('content_assets.read')" index="/content/methods">
              <el-icon><Connection /></el-icon>
              <template #title>方法论</template>
            </el-menu-item>
            <el-menu-item v-if="auth.hasPerm('content_assets.read')" index="/content/system-prompts">
              <el-icon><Tickets /></el-icon>
              <template #title>系统提示词</template>
            </el-menu-item>
            <el-menu-item v-if="auth.hasPerm('content_assets.read')" index="/content/workflows">
              <el-icon><Share /></el-icon>
              <template #title>工作流</template>
            </el-menu-item>
          </el-menu-item-group>

          <el-menu-item-group v-if="auth.hasAnyPerm(['feedback.read', 'feedback_materials.read', 'change_proposals.read', 'audit.read', 'user_preferences.read'])" title="运营">
            <el-menu-item v-if="auth.hasPerm('feedback.read')" index="/feedback">
              <el-icon><ChatLineRound /></el-icon>
              <template #title>
                <span class="menu-text">反馈池</span>
                <span v-if="pendingFeedbackCount > 0" class="ht-nav-badge">
                  {{ pendingFeedbackCount > 99 ? '99+' : pendingFeedbackCount }}
                </span>
              </template>
            </el-menu-item>
            <el-menu-item v-if="auth.hasPerm('feedback_materials.read')" index="/feedback-materials">
              <el-icon><Collection /></el-icon>
              <template #title>
                <span class="menu-text">素材池</span>
                <span v-if="availableMaterialCount > 0" class="ht-nav-badge">
                  {{ availableMaterialCount > 99 ? '99+' : availableMaterialCount }}
                </span>
              </template>
            </el-menu-item>
            <el-menu-item v-if="auth.hasPerm('change_proposals.read')" index="/change-proposals">
              <el-icon><Operation /></el-icon>
              <template #title>
                <span class="menu-text">提案池</span>
                <span v-if="pendingCount > 0" class="ht-nav-badge">
                  {{ pendingCount > 99 ? '99+' : pendingCount }}
                </span>
              </template>
            </el-menu-item>
            <el-menu-item v-if="auth.hasPerm('audit.read')" index="/audit">
              <el-icon><DataAnalysis /></el-icon>
              <template #title>审计中心</template>
            </el-menu-item>
            <el-menu-item v-if="auth.hasPerm('user_preferences.read')" index="/user-preferences">
              <el-icon><User /></el-icon>
              <template #title>用户偏好</template>
            </el-menu-item>
          </el-menu-item-group>

          <el-menu-item-group v-if="auth.hasPerm('plugin_builds.read')" title="发布">
            <el-menu-item index="/plugin-builds">
              <el-icon><Promotion /></el-icon>
              <template #title>插件包发放</template>
            </el-menu-item>
          </el-menu-item-group>

          <el-menu-item-group v-if="auth.hasAnyPerm(['admin_users.read', 'admin_roles.read'])" title="系统">
            <el-menu-item v-if="auth.hasPerm('admin_users.read')" index="/admin-users">
              <el-icon><User /></el-icon>
              <template #title>后台用户</template>
            </el-menu-item>
            <el-menu-item v-if="auth.hasPerm('admin_roles.read')" index="/admin-roles">
              <el-icon><Lock /></el-icon>
              <template #title>后台角色</template>
            </el-menu-item>
          </el-menu-item-group>
        </el-menu>
      </div>
      <div class="aside-user" :class="{ 'aside-user--mini': collapsed }">
        <span class="ht-avatar">{{ userInitials }}</span>
        <div v-if="!collapsed" class="aside-user__meta">
          <div class="aside-user__name">{{ auth.session?.display_name || auth.session?.username }}</div>
          <div class="aside-user__role">{{ auth.isSuper ? '超级管理员' : '运营' }}</div>
        </div>
      </div>
    </el-aside>
    <el-container>
      <el-header class="header">
        <div class="header-left">
          <span
            class="ht-icon-btn"
            :title="collapsed ? '展开侧栏' : '收起侧栏'"
            @click="prefs.toggleSidebar()"
          >
            <el-icon><Fold v-if="!collapsed" /><Expand v-else /></el-icon>
          </span>
          <div class="header-title-group">
            <span class="page-title">{{ pageTitle }}</span>
            <Breadcrumb />
          </div>
        </div>
        <div class="header-right">
          <el-tooltip content="命令面板 (⌘K / Ctrl+K)" placement="bottom">
            <span class="ht-icon-btn" @click="paletteOpen = true">
              <el-icon><Search /></el-icon>
            </span>
          </el-tooltip>
          <el-tooltip content="待复核提案" placement="bottom">
            <span class="ht-icon-btn" @click="goPending">
              <el-badge
                :value="pendingCount"
                :hidden="pendingCount === 0"
                :max="99"
                class="header-badge"
              >
                <el-icon><BellFilled /></el-icon>
              </el-badge>
            </span>
          </el-tooltip>
          <el-tooltip :content="themeTooltip" placement="bottom">
            <span class="ht-icon-btn" @click="cycleTheme">
              <el-icon>
                <Sunny v-if="prefs.resolvedTheme === 'light'" />
                <Moon v-else />
              </el-icon>
            </span>
          </el-tooltip>
          <el-tooltip content="偏好设置" placement="bottom">
            <span class="ht-icon-btn" @click="settingsOpen = true">
              <el-icon><Tools /></el-icon>
            </span>
          </el-tooltip>
          <el-divider direction="vertical" />
          <div class="user">
            <el-icon><User /></el-icon>
            <span>{{ auth.session?.display_name || auth.session?.username }}</span>
            <el-tag v-if="auth.isSuper" type="warning" size="small" effect="plain">超管</el-tag>
            <el-button link type="primary" @click="logout">登出</el-button>
          </div>
        </div>
      </el-header>
      <el-main>
        <router-view />
      </el-main>
    </el-container>

    <CommandPalette v-model:visible="paletteOpen" />

    <el-drawer
      v-model="settingsOpen"
      title="偏好设置"
      direction="rtl"
      size="320px"
    >
      <el-form label-position="top">
        <el-form-item label="主题">
          <el-segmented
            :model-value="prefs.theme"
            :options="themeOptions"
            @change="(v: any) => prefs.setTheme(v)"
          />
        </el-form-item>
        <el-form-item label="界面密度">
          <el-segmented
            :model-value="prefs.density"
            :options="densityOptions"
            @change="(v: any) => prefs.setDensity(v)"
          />
        </el-form-item>
        <el-form-item label="字号">
          <el-segmented
            :model-value="prefs.fontSize"
            :options="fontSizeOptions"
            @change="(v: any) => prefs.setFontSize(v)"
          />
        </el-form-item>
        <el-form-item label="侧栏默认状态">
          <el-switch
            :model-value="prefs.sidebarCollapsed"
            active-text="折叠"
            inactive-text="展开"
            @change="(v: any) => prefs.setSidebarCollapsed(!!v)"
          />
        </el-form-item>
      </el-form>
      <el-alert
        type="info"
        :closable="false"
        title="偏好保存在浏览器本地，仅影响当前设备。"
        style="margin-top: var(--ht-space-4)"
      />
    </el-drawer>
  </el-container>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  Avatar,
  BellFilled,
  ChatLineRound,
  Collection,
  Connection,
  DataAnalysis,
  DataLine,
  Document,
  Expand,
  Files,
  Fold,
  Grid,
  Key,
  Link,
  Moon,
  Odometer,
  Operation,
  Position,
  Lock,
  MapLocation,
  Promotion,
  Refresh,
  Search,
  Share,
  Sunny,
  Tickets,
  Tools,
  User,
} from '@element-plus/icons-vue'
import { useAuthStore } from '../stores/auth'
import { usePreferencesStore } from '../stores/preferences'
import BrandMark from '../components/BrandMark.vue'
import Breadcrumb from '../components/Breadcrumb.vue'
import CommandPalette from '../components/CommandPalette.vue'
import { useShortcut } from '../composables/useShortcut'
import { changeProposalApi } from '../api/changeProposals'
import { feedbackApi } from '../api/feedback'
import { feedbackMaterialApi } from '../api/feedbackMaterials'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const prefs = usePreferencesStore()

const collapsed = computed(() => prefs.sidebarCollapsed)
const asideWidth = computed(() => (collapsed.value ? '64px' : '240px'))

const activeMenu = computed<string>(() => {
  const fromMeta = route.meta?.menuKey
  if (typeof fromMeta === 'string') return fromMeta
  return route.path
})

const pageTitle = computed<string>(() => {
  const raw = route.meta?.breadcrumb
  if (Array.isArray(raw) && raw.length > 0) return String(raw[raw.length - 1])
  return 'vangogh'
})

const userInitials = computed<string>(() => {
  const name = auth.session?.display_name || auth.session?.username || ''
  if (!name) return '?'
  // 中文取首字，英文取前两位大写
  if (/\p{Script=Han}/u.test(name[0])) return name[0]
  return name.slice(0, 2).toUpperCase()
})

const themeOptions = [
  { label: '浅色', value: 'light' },
  { label: '深色', value: 'dark' },
  { label: '跟随', value: 'system' },
]
const densityOptions = [
  { label: '舒适', value: 'comfortable' },
  { label: '紧凑', value: 'compact' },
]
const fontSizeOptions = [
  { label: '小', value: 'sm' },
  { label: '中', value: 'md' },
  { label: '大', value: 'lg' },
]

const themeTooltip = computed(() => {
  if (prefs.theme === 'system') return '主题：跟随系统'
  return prefs.resolvedTheme === 'dark' ? '主题：深色' : '主题：浅色'
})

function cycleTheme() {
  const order: Array<'light' | 'dark' | 'system'> = ['light', 'dark', 'system']
  const next = order[(order.indexOf(prefs.theme) + 1) % order.length]
  prefs.setTheme(next)
}

const settingsOpen = ref(false)
const paletteOpen = ref(false)

useShortcut(['cmd+k', 'ctrl+k'], () => {
  paletteOpen.value = true
}, { allowInInput: true })

const pendingCount = ref(0)
const pendingFeedbackCount = ref(0)
const availableMaterialCount = ref(0)
let pendingTimer: number | null = null

async function refreshPending() {
  if (!auth.hasPerm('change_proposals.read')) {
    pendingCount.value = 0
    return
  }
  try {
    const items = await changeProposalApi.list({ status: 'proposed' })
    pendingCount.value = items.length
  } catch {
    // 静默：未登录或权限不足时不打扰用户
  }
}

async function refreshPendingFeedback() {
  if (!auth.hasPerm('feedback.read')) {
    pendingFeedbackCount.value = 0
    return
  }
  try {
    const items = await feedbackApi.list('new')
    pendingFeedbackCount.value = items.length
  } catch {
    // 静默：未登录或权限不足时不打扰用户
  }
}

async function refreshAvailableMaterials() {
  if (!auth.hasPerm('feedback_materials.read')) {
    availableMaterialCount.value = 0
    return
  }
  try {
    const items = await feedbackMaterialApi.list({ status: 'available' })
    availableMaterialCount.value = items.length
  } catch {
    // 静默：未登录或权限不足时不打扰用户
  }
}

function refreshAll() {
  void refreshPending()
  void refreshPendingFeedback()
  void refreshAvailableMaterials()
}

function goPending() {
  void router.push('/change-proposals?status=proposed')
}

function logout() {
  auth.clear()
  void router.replace('/login')
}

function startPolling() {
  if (pendingTimer !== null) return
  pendingTimer = window.setInterval(refreshAll, 30_000)
}

function stopPolling() {
  if (pendingTimer === null) return
  window.clearInterval(pendingTimer)
  pendingTimer = null
}

function onVisibilityChange() {
  if (document.hidden) {
    stopPolling()
  } else {
    refreshAll()
    startPolling()
  }
}

onMounted(() => {
  if (!document.hidden) {
    refreshAll()
    startPolling()
  }
  document.addEventListener('visibilitychange', onVisibilityChange)
})

onBeforeUnmount(() => {
  stopPolling()
  document.removeEventListener('visibilitychange', onVisibilityChange)
})
</script>

<style scoped>
.layout {
  height: 100vh;
}

.aside {
  background: var(--ht-aside-bg);
  display: flex;
  flex-direction: column;
  transition: width 0.2s ease;
  border-right: 1px solid var(--ht-aside-divider);
}

.logo {
  height: 56px;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--ht-space-2);
  color: var(--ht-text-strong);
  font-weight: 700;
  border-bottom: 1px solid var(--ht-aside-divider);
}
.logo-text {
  font-size: 20px;
  font-weight: 800;
  letter-spacing: 2px;
  line-height: 1;
  background: var(--ht-brand-gradient);
  -webkit-background-clip: text;
  background-clip: text;
  -webkit-text-fill-color: transparent;
  color: transparent;
  white-space: nowrap;
}
.logo--mini {
  /* 收起时只剩图标，略放大占位 */
  --brand-mark-size: 28px;
}
.logo:hover :deep(.brand-mark i) {
  /* 26px 上加粗描边会把三条弧糊成一团，只给一点辉光 */
  filter: drop-shadow(0 0 2px currentColor);
}

.aside-nav {
  flex: 1;
  overflow-y: auto;
  padding: var(--ht-space-2) 0;
}

.aside :deep(.el-menu) {
  border-right: 0;
}
.aside :deep(.el-menu-item) {
  color: var(--ht-aside-text);
  height: 40px;
  line-height: 40px;
  margin: 2px 10px;
  border-radius: var(--ht-radius-lg);
  font-size: var(--ht-font-size-sm);
  font-weight: 500;
}
.aside.collapsed :deep(.el-menu-item) {
  margin: 2px 6px;
}
.aside :deep(.el-menu-item:hover) {
  background: var(--ht-aside-bg-hover);
  color: var(--ht-text-strong);
}
.aside :deep(.el-menu-item.is-active) {
  background: var(--ht-aside-active-bg);
  color: var(--ht-aside-text-active);
}
.aside :deep(.el-menu-item-group__title) {
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--ht-aside-group-title);
  padding: 14px 20px 6px;
  line-height: 1;
}
.aside :deep(.el-menu--collapse .el-menu-item-group__title) {
  display: none;
}
.menu-text {
  flex: 1;
}

.aside-user {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  gap: var(--ht-space-3);
  padding: var(--ht-space-3) var(--ht-space-4);
  border-top: 1px solid var(--ht-aside-divider);
}
.aside-user--mini {
  justify-content: center;
  padding: var(--ht-space-3) 0;
}
.aside-user__meta {
  min-width: 0;
}
.aside-user__name {
  font-size: var(--ht-font-size-sm);
  font-weight: 600;
  color: var(--ht-text-strong);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.aside-user__role {
  font-size: 11px;
  color: var(--ht-text-muted);
}

.header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  background: var(--ht-header-bg);
  border-bottom: 1px solid var(--ht-header-border);
  padding: 0 var(--ht-space-4);
}
.header-left {
  display: flex;
  align-items: center;
  gap: var(--ht-space-3);
}
.header-title-group {
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 2px;
}
.page-title {
  font-size: var(--ht-font-size-lg);
  font-weight: 700;
  color: var(--ht-text-strong);
  white-space: nowrap;
  line-height: 1.2;
}
.header-title-group :deep(.bc) {
  font-size: var(--ht-font-size-xs);
}
.header-right {
  display: flex;
  align-items: center;
  gap: var(--ht-space-2);
}
.header-badge :deep(.el-badge__content) {
  z-index: 1;
}
.user {
  display: flex;
  align-items: center;
  gap: var(--ht-space-2);
  color: var(--ht-text-muted);
  font-size: var(--ht-font-size-sm);
}
</style>
