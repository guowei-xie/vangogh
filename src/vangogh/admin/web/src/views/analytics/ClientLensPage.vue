<template>
  <div class="lens-page">
    <LensToolbar
      :state="state"
      :shows="shows"
      :on-preset-change="onPresetChange"
      :on-range-change="onRangeChange"
      :role-packs="packs ?? []"
      @refresh="reload"
    />

    <LensNotes :notes="notes" />

    <el-tabs v-model="state.tab" class="lens-tabs">
      <el-tab-pane label="概览" name="overview" lazy>
        <ClientOverviewPanel
          :overview="overview.data.value"
          :tools="tools.data.value"
          :state="overview.state.value"
          :tools-state="tools.state.value"
          :drill="drill"
          @retry="reload"
        />
      </el-tab-pane>
      <el-tab-pane label="角色包" name="role-packs" lazy>
        <ClientRolePacksPanel
          :data="rolePacks.data.value"
          :state="rolePacks.state.value"
          :summary="overview.data.value?.summary ?? null"
          :drill="drill"
          @retry="reload"
        />
      </el-tab-pane>
      <el-tab-pane label="分析师" name="analysts" lazy>
        <ClientAnalystsPanel
          :data="analysts.data.value"
          :state="analysts.state.value"
          :drill="drill"
          @retry="reload"
        />
      </el-tab-pane>
      <el-tab-pane label="内容消费" name="content" lazy>
        <ConsumptionPanel
          :data="content.data.value"
          :state="content.state.value"
          lens="client"
          @retry="reload"
        />
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<script setup lang="ts">
import LensNotes from '../../components/LensNotes.vue'
import { computed, onMounted, ref, watch } from 'vue'

import {
  analyticsApi,
  type ClientAnalystsResp,
  type ClientQuery,
  type ClientOverviewResp,
  type ClientRolePacksResp,
  type ClientToolsResp,
  type ConsumptionResp,
} from '../../api/analytics'
import { rolePacksApi, type RolePackListItem } from '../../api/rolePacks'
import { usePanelState } from '../../composables/usePanelState'
import { useAuthStore } from '../../stores/auth'
import ClientAnalystsPanel from './panels/ClientAnalystsPanel.vue'
import ClientOverviewPanel from './panels/ClientOverviewPanel.vue'
import ClientRolePacksPanel from './panels/ClientRolePacksPanel.vue'
import ConsumptionPanel from './panels/ConsumptionPanel.vue'
import LensToolbar from './LensToolbar.vue'
import { useLensFilters } from './useLensFilters'
import type { AuditDrill } from '../../utils/auditLink'

const { state, query, shows, onPresetChange, onRangeChange } = useLensFilters({
  accepts: ['role_code'],
  defaultTab: 'overview',
})

const auth = useAuthStore()

/**
 * 各面板下钻到调用明细的公共条件：看板当下的时间窗 + 角色筛选。
 * 审计中心要 audit.read；没有这个权限时给 null，面板只显示数字、不出链接，
 * 免得点进去被路由守卫挡住、看起来像功能坏了。
 */
const drill = computed<AuditDrill | null>(() =>
  auth.hasPerm('audit.read')
    ? {
        from: query.value.from,
        to: query.value.to,
        source: 'client',
        role_code: query.value.role_code,
      }
    : null,
)

// 角色筛选下拉的选项。/role-packs 会连带跑一次全库过时引用扫描，是个贵请求，
// 拉一次就够——筛选条不随 Tab 变化。
const packs = ref<RolePackListItem[] | null>(null)

onMounted(async () => {
  if (!auth.hasPerm('role_packs.read')) return
  try {
    packs.value = await rolePacksApi.list()
  } catch {
    packs.value = null // 取不到就退化成「全部角色包」，不打断页面
  }
})

const overview = usePanelState<ClientOverviewResp>()
const tools = usePanelState<ClientToolsResp>()
const rolePacks = usePanelState<ClientRolePacksResp>()
const analysts = usePanelState<ClientAnalystsResp>()
const content = usePanelState<ConsumptionResp>()

/**
 * 每个 Tab 只拉自己那份，不会一次打四个聚合接口。
 *
 * 表驱动而不是 if 链：`Object.keys(LOADERS)` 因此可以和 `<el-tab-pane name>`
 * 对账——「加了 Tab 忘了加 loader」本来的表现是切过去永远 loading。
 */
const LOADERS: Record<string, (q: ClientQuery) => Promise<unknown>> = {
  overview: (q) =>
    Promise.all([
      overview.load(() => analyticsApi.client.overview(q)),
      tools.load(() => analyticsApi.client.tools(q)),
    ]),
  'role-packs': (q) => rolePacks.load(() => analyticsApi.client.rolePacks(q)),
  analysts: (q) => analysts.load(() => analyticsApi.client.analysts(q)),
  content: (q) => content.load(() => analyticsApi.client.content(q)),
}

// 已拉过的 (tab, 筛选) 组合不再重拉：el-tab-pane 的 lazy 只延迟首次挂载、不拦
// 请求，所以「概览 → 角色包 → 概览」以前会把概览那两个聚合白跑一遍。筛选一变
// key 就变，缓存自动失效，不需要额外的清理逻辑。
const loaded = new Map<string, string>()
const filterKey = computed(() => JSON.stringify(query.value))

async function loadTab(tab: string) {
  if (loaded.get(tab) === filterKey.value) return
  loaded.set(tab, filterKey.value)
  await LOADERS[tab]?.(query.value)
}

/** 刷新按钮要能强制重拉，所以先清缓存。 */
function reload() {
  loaded.clear()
  void loadTab(state.tab)
}

// watch 原始值而不是新数组：getter 每次返回新数组会让 Vue 失去「值没变就不跑」
// 的短路能力，等价筛选切换也会重新请求。
watch([filterKey, () => state.tab], () => void loadTab(state.tab), { immediate: true })

// notes 是 lens 级常量，哪个 Tab 先加载成功就用它那份。
const panels = [overview, tools, rolePacks, analysts, content]
const notes = computed(() => panels.find((p) => p.data.value)?.data.value?.meta.notes ?? [])
</script>

<style scoped>
.lens-tabs {
  margin-top: 4px;
}
</style>
