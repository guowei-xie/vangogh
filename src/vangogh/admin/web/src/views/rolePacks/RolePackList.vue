<template>
  <ScopedRolePackAlert noun="信息" />
  <div class="page-toolbar">
    <div class="page-toolbar__title">
      <span class="page-toolbar__title-text">角色包总览</span>
      <el-tag v-if="archived" size="small" type="info" effect="dark" round>已归档</el-tag>
      <el-tag size="small" type="info" round>共 {{ rows.length }}</el-tag>
    </div>
    <div class="page-toolbar__actions">
      <el-button @click="load">刷新</el-button>
      <el-button
        v-if="!archived && !scoped"
        plain
        @click="$router.push('/role-packs/archived')"
      >
        归档 {{ archivedCount > 0 ? `(${archivedCount})` : '' }}
      </el-button>
      <el-button v-else plain @click="$router.push('/role-packs')">返回在用</el-button>
      <el-button v-if="!archived && !scoped" type="primary" @click="openCreate">
        新建角色包
      </el-button>
    </div>
  </div>

  <el-table :data="rows" v-loading="loading" border>
    <el-table-column prop="code" label="code" width="200" />
    <el-table-column prop="name" label="名称" />
    <el-table-column prop="description" label="描述" show-overflow-tooltip />
    <el-table-column prop="current_version" label="当前版本" width="140" />
    <el-table-column label="状态" width="110">
      <template #default="{ row }">
        <StatusTag :status="row.status" kind="asset" />
      </template>
    </el-table-column>
    <el-table-column label="过时引用" width="140" align="center">
      <template #default="{ row }">
        <el-popover
          v-if="row.current_version_stale_ref_count > 0"
          placement="left"
          :width="360"
          trigger="hover"
        >
          <template #reference>
            <el-badge :value="row.current_version_stale_ref_count" type="warning">
              <el-tag type="warning" size="small">待重 compose</el-tag>
            </el-badge>
          </template>
          <div style="margin-bottom: 6px; color: var(--ht-text-muted); font-size: 12px">
            发布中版本 {{ row.current_version }} 引用了 {{ row.current_version_stale_ref_count }} 个已过时资产
          </div>
          <el-table :data="row.current_version_stale_refs" border size="small" max-height="320">
            <el-table-column label="类型" width="100">
              <template #default="cell">{{ categoryLabel(cell.row.kind) }}</template>
            </el-table-column>
            <el-table-column prop="code" label="code" show-overflow-tooltip />
            <el-table-column label="过时原因" width="110">
              <template #default="cell">
                <el-tag type="warning" size="small">{{ staleLabel(cell.row.reason) }}</el-tag>
              </template>
            </el-table-column>
          </el-table>
        </el-popover>
        <span v-else style="color: var(--ht-text-muted)">—</span>
      </template>
    </el-table-column>
    <el-table-column label="操作" width="180" fixed="right">
      <template #default="{ row }">
        <el-button link type="primary" @click="$router.push(`/role-packs/${row.code}`)">
          详情/版本
        </el-button>
        <el-button
          v-if="!archived && !scoped && row.status !== 'archived'"
          link
          type="danger"
          @click="onDelete(row)"
        >
          删除
        </el-button>
        <el-button v-if="archived && !scoped" link type="primary" @click="onRestore(row)">
          恢复
        </el-button>
      </template>
    </el-table-column>
    <template #empty>
      <span style="color: var(--ht-text-muted)">
        {{ archived ? '归档目录为空' : '暂无角色包' }}
      </span>
    </template>
  </el-table>

  <el-dialog v-model="createOpen" title="新建角色包" width="420">
    <el-form label-width="80px">
      <el-form-item label="code">
        <el-input v-model="newPack.code" placeholder="如 ba_growth" />
      </el-form-item>
      <el-form-item label="名称">
        <el-input v-model="newPack.name" />
      </el-form-item>
      <el-form-item label="描述">
        <el-input v-model="newPack.description" type="textarea" :rows="3" />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="createOpen = false">取消</el-button>
      <el-button type="primary" @click="submitCreate">创建</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { rolePacksApi, type RolePackListItem } from '../../api/rolePacks'
import ScopedRolePackAlert from '../../components/ScopedRolePackAlert.vue'
import { useAuthStore } from '../../stores/auth'
import StatusTag from '../../components/StatusTag.vue'
import { categoryLabel, staleLabel } from '../../utils/enums'
import {
  deleteRolePackWithConfirm,
  restoreRolePackWithConfirm,
} from '../../utils/deleteRolePack'

const props = defineProps<{ archived?: boolean }>()

const rows = ref<RolePackListItem[]>([])
const loading = ref(false)
const createOpen = ref(false)
const newPack = reactive({ code: '', name: '', description: '' })
// 仅在 active 视图展示"归档 (N) →"角标；archived 视图无需双查。
const archivedCount = ref(0)
// 角色运营只见本角色包，且不能新建 / 归档 / 恢复角色包：相关入口不展示。
const scoped = computed(() => useAuthStore().scopedRolePack !== null)

async function load() {
  loading.value = true
  try {
    rows.value = await rolePacksApi.list({ archived: props.archived ? true : undefined })
    if (!props.archived) {
      // 顺手刷一下归档计数。失败静默不打扰主流程。
      try {
        const archivedRows = await rolePacksApi.list({ archived: true })
        archivedCount.value = archivedRows.length
      } catch {
        archivedCount.value = 0
      }
    }
  } finally {
    loading.value = false
  }
}
function openCreate() {
  newPack.code = ''
  newPack.name = ''
  newPack.description = ''
  createOpen.value = true
}
async function submitCreate() {
  if (!newPack.code || !newPack.name) return ElMessage.warning('code 与名称必填')
  await rolePacksApi.create({
    code: newPack.code,
    name: newPack.name,
    description: newPack.description || undefined,
  })
  ElMessage.success('已创建')
  createOpen.value = false
  await load()
}
async function onDelete(row: RolePackListItem) {
  // 列表层没拿到 versions/pin 详情，仅靠 status 做即时拦截；其余前置校验留给后端 422 兜底。
  if (row.status === 'active') {
    return ElMessage.warning(`「${row.code}」仍 active，请先在详情页把状态降到 draft 后再删除`)
  }
  if (await deleteRolePackWithConfirm(row)) await load()
}
async function onRestore(row: RolePackListItem) {
  if (await restoreRolePackWithConfirm(row)) await load()
}

watch(() => props.archived, () => load())
onMounted(load)
</script>
