<template>
  <div class="dashboard">
    <div class="page-toolbar page-toolbar--actions-only">
      <div class="page-toolbar__actions">
        <el-button :icon="Refresh" @click="refresh">刷新</el-button>
      </div>
    </div>

    <WorkbenchTab :packs="packs" :reload-key="reloadKey" @go-lens="goLens" />
  </div>
</template>

<script setup lang="ts">
import { Refresh } from '@element-plus/icons-vue'
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import { rolePacksApi, type RolePackListItem } from '../../api/rolePacks'
import { useAuthStore } from '../../stores/auth'
import WorkbenchTab from './WorkbenchTab.vue'

/**
 * 工作台。它回答的是「当前有多少待办」，口径固定（status=new/available/proposed、
 * 近 7 日、>3 天超时），所以从来不吃时间窗与来源筛选。
 *
 * 分析视图已经按业务对象拆成了三个独立页面（/analytics/client、
 * /analytics/data-apps、/analytics/flywheel），不再挤在这一页的 Tab 里——
 * 一套 Tab 服务三种业务对象，正是「切了来源却货不对版」的成因。
 */
const router = useRouter()
const auth = useAuthStore()

const reloadKey = ref(0)
const packs = ref<RolePackListItem[] | null>(null)

async function loadPacks() {
  if (!auth.hasPerm('role_packs.read')) return
  try {
    packs.value = await rolePacksApi.list()
  } catch {
    packs.value = null // 取不到就退化，不打断页面
  }
}

function refresh() {
  reloadKey.value++
  void loadPacks()
}

function goLens(path: string) {
  void router.push(path)
}

onMounted(loadPacks)
</script>
