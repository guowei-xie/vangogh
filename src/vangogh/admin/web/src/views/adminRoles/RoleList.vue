<template>
  <div class="page-toolbar">
    <div class="filters">
      <el-input
        v-model="search"
        placeholder="按 code / 名称 搜索"
        clearable
        :prefix-icon="Search"
        style="width: 240px"
      />
    </div>
    <div>
      <el-button @click="load">刷新</el-button>
      <el-button
        type="primary"
        :disabled="!canWrite"
        @click="$router.push('/admin-roles/new')"
      >
        新建角色
      </el-button>
    </div>
  </div>

  <el-table :data="visibleRows" v-loading="loading" border>
    <el-table-column prop="id" label="ID" width="80" />
    <el-table-column prop="code" label="code" min-width="160" />
    <el-table-column label="名称" min-width="180">
      <template #default="{ row }">
        {{ row.name }}
        <el-tag v-if="row.builtin" type="warning" size="small" effect="plain" style="margin-left: 6px">
          内置
        </el-tag>
      </template>
    </el-table-column>
    <el-table-column prop="description" label="描述" min-width="240" show-overflow-tooltip />
    <el-table-column label="权限数" width="100">
      <template #default="{ row }">{{ row.permission_count }}</template>
    </el-table-column>
    <el-table-column label="绑定用户数" width="110">
      <template #default="{ row }">{{ row.user_count }}</template>
    </el-table-column>
    <el-table-column label="操作" width="180" fixed="right">
      <template #default="{ row }">
        <el-button link type="primary" @click="$router.push(`/admin-roles/${row.id}`)">
          详情
        </el-button>
        <el-button
          link
          type="danger"
          :disabled="!canWrite || row.user_count > 0 || row.builtin"
          @click="onDelete(row)"
        >
          删除
        </el-button>
      </template>
    </el-table-column>
  </el-table>

  <div class="pager">
    <el-pagination
      v-model:current-page="page"
      v-model:page-size="pageSize"
      :total="filteredRows.length"
      :page-sizes="[20, 50, 100]"
      layout="total, sizes, prev, pager, next, jumper"
      background
    />
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Search } from '@element-plus/icons-vue'
import { adminRolesApi, type AdminRoleListItem } from '../../api/adminRoles'
import { useAuthStore } from '../../stores/auth'
import { confirmDanger } from '../../utils/confirmDanger'
import { useClientPagination } from '../../composables/useClientPagination'

const auth = useAuthStore()
const rows = ref<AdminRoleListItem[]>([])
const loading = ref(false)
const search = ref('')
const canWrite = computed(() => auth.hasPerm('admin_roles.write'))

const filteredRows = computed(() => {
  if (!search.value) return rows.value
  const q = search.value.toLowerCase()
  return rows.value.filter(
    (r) => r.code.toLowerCase().includes(q) || r.name.toLowerCase().includes(q),
  )
})

const { page, pageSize, visibleRows } = useClientPagination(filteredRows)

async function load() {
  loading.value = true
  try {
    rows.value = await adminRolesApi.list()
  } finally {
    loading.value = false
  }
}

async function onDelete(row: AdminRoleListItem) {
  const ok = await confirmDanger({
    title: `删除角色 ${row.code}？`,
    content: '角色权限绑定会随角色被一并删除；用户绑定为 0 时才允许删除。',
    confirmText: '删除',
  })
  if (!ok) return
  try {
    await adminRolesApi.remove(row.id)
    ElMessage.success('已删除')
    await load()
  } catch {
    // 拦截器已 toast
  }
}

onMounted(load)
</script>

<style scoped>
.filters {
  display: flex;
  gap: 8px;
}
.pager {
  display: flex;
  justify-content: flex-end;
  margin-top: 12px;
}
</style>
