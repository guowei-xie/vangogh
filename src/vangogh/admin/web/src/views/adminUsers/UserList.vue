<template>
  <div class="page-toolbar">
    <div class="filters">
      <el-tag v-if="archived" size="small" type="info" effect="dark" round>已归档</el-tag>
      <el-input
        v-model="search"
        placeholder="按 用户名 / 显示名 搜索"
        clearable
        :prefix-icon="Search"
        style="width: 240px"
      />
      <el-checkbox v-if="!archived" v-model="onlyPending" border>
        仅看待授权{{ pendingCount > 0 ? `(${pendingCount})` : '' }}
      </el-checkbox>
    </div>
    <div>
      <el-button v-if="!archived && canWrite" type="primary" @click="openCreate">
        新建本地账号
      </el-button>
      <el-button @click="load">刷新</el-button>
      <el-button
        v-if="!archived"
        plain
        @click="$router.push('/admin-users/archived')"
      >
        归档 {{ archivedCount > 0 ? `(${archivedCount})` : '' }}
      </el-button>
      <el-button v-else plain @click="$router.push('/admin-users')">返回在用</el-button>
    </div>
  </div>

  <el-table :data="visibleRows" v-loading="loading" border>
    <el-table-column prop="id" label="ID" width="80" />
    <el-table-column prop="username" label="用户名" min-width="140" />
    <el-table-column prop="display_name" label="显示名" min-width="160" />
    <el-table-column label="超管" width="80">
      <template #default="{ row }">
        <el-tag v-if="row.is_super" type="warning" size="small" effect="plain">超管</el-tag>
        <span v-else style="color: #c0c4cc">—</span>
      </template>
    </el-table-column>
    <el-table-column label="状态" width="100">
      <template #default="{ row }">
        <el-tag v-if="row.status === 'active'" type="success" size="small">启用</el-tag>
        <el-tag v-else type="info" size="small">禁用</el-tag>
      </template>
    </el-table-column>
    <el-table-column label="角色" min-width="220">
      <template #default="{ row }">
        <el-tag v-if="isPending(row)" type="warning" size="small" effect="dark">待授权</el-tag>
        <span v-else-if="!row.role_codes.length" style="color: #c0c4cc">—</span>
        <el-tag
          v-for="c in row.role_codes"
          :key="c"
          size="small"
          style="margin-right: 4px; margin-bottom: 2px"
        >{{ c }}</el-tag>
      </template>
    </el-table-column>
    <el-table-column label="最近登录" width="160">
      <template #default="{ row }">
        {{ row.last_login_at ? formatDateTime(row.last_login_at) : '—' }}
      </template>
    </el-table-column>
    <el-table-column label="创建时间" width="160">
      <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
    </el-table-column>
    <el-table-column label="操作" width="240" fixed="right">
      <template #default="{ row }">
        <el-button link type="primary" @click="$router.push(`/admin-users/${row.id}`)">
          详情
        </el-button>
        <el-button
          v-if="!archived"
          link
          type="danger"
          :disabled="!canWrite || row.id === auth.session?.user_id"
          @click="onDisable(row)"
        >
          禁用
        </el-button>
        <el-button
          v-if="archived"
          link
          type="primary"
          :disabled="!canWrite"
          @click="onEnable(row)"
        >
          恢复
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

  <el-dialog v-model="createOpen" title="新建本地账号" width="480" :close-on-click-modal="false">
    <el-form ref="createFormRef" :model="createForm" :rules="createRules" label-width="88px">
      <el-form-item label="用户名" prop="username">
        <el-input v-model="createForm.username" placeholder="3~64 位字母、数字或 _ . -" />
      </el-form-item>
      <el-form-item label="显示名" prop="display_name">
        <el-input v-model="createForm.display_name" placeholder="可选，默认同用户名" />
      </el-form-item>
      <el-form-item label="初始密码" prop="password">
        <el-input
          v-model="createForm.password"
          type="password"
          show-password
          autocomplete="new-password"
          placeholder="至少 8 位"
        />
      </el-form-item>
    </el-form>
    <p class="dialog-tip">新账号默认无任何角色，创建后在详情页授权。</p>
    <template #footer>
      <el-button @click="createOpen = false">取消</el-button>
      <el-button type="primary" :loading="creating" @click="onCreate">创建</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { Search } from '@element-plus/icons-vue'
import { adminUsersApi, type AdminUserListItem } from '../../api/adminUsers'
import { useAuthStore } from '../../stores/auth'
import { formatDateTime } from '../../utils/format'
import { confirmDanger } from '../../utils/confirmDanger'
import { useClientPagination } from '../../composables/useClientPagination'

const props = defineProps<{ archived?: boolean }>()

const auth = useAuthStore()
const rows = ref<AdminUserListItem[]>([])
const loading = ref(false)
const search = ref('')
const onlyPending = ref(false)
const archivedCount = ref(0)
const canWrite = computed(() => auth.hasPerm('admin_users.write'))

const router = useRouter()
const createOpen = ref(false)
const creating = ref(false)
const createFormRef = ref<FormInstance>()
const createForm = reactive({ username: '', display_name: '', password: '' })
const createRules: FormRules = {
  username: [
    { required: true, message: '请输入用户名', trigger: 'blur' },
    { pattern: /^[A-Za-z0-9_.-]{3,64}$/, message: '3~64 位字母、数字或 _ . -', trigger: 'blur' },
  ],
  password: [
    { required: true, message: '请输入初始密码', trigger: 'blur' },
    { min: 8, max: 128, message: '密码长度 8~128 位', trigger: 'blur' },
  ],
}

function openCreate() {
  createForm.username = ''
  createForm.display_name = ''
  createForm.password = ''
  createOpen.value = true
  createFormRef.value?.clearValidate()
}

async function onCreate() {
  if (!(await createFormRef.value?.validate().catch(() => false))) return
  creating.value = true
  try {
    const user = await adminUsersApi.create({
      username: createForm.username.trim(),
      password: createForm.password,
      display_name: createForm.display_name.trim() || null,
    })
    createOpen.value = false
    ElMessage.success('已创建，请为该账号授权')
    void router.push(`/admin-users/${user.id}`)
  } catch {
    // 拦截器已 toast（如用户名已存在）
  } finally {
    creating.value = false
  }
}

// 待授权 = 新建（手动建号 / 飞书首登自动建号）后尚未授权的账号：启用、非超管、无任何角色。
function isPending(r: AdminUserListItem) {
  return r.status === 'active' && !r.is_super && !r.role_codes.length
}

const pendingCount = computed(() => rows.value.filter(isPending).length)

const filteredRows = computed(() => {
  return rows.value.filter((r) => {
    if (onlyPending.value && !isPending(r)) return false
    if (search.value) {
      const q = search.value.toLowerCase()
      return (
        r.username.toLowerCase().includes(q) || r.display_name.toLowerCase().includes(q)
      )
    }
    return true
  })
})

const { page, pageSize, visibleRows } = useClientPagination(filteredRows)

async function load() {
  loading.value = true
  try {
    rows.value = await adminUsersApi.list({
      archived: props.archived ? true : undefined,
    })
    if (!props.archived) {
      try {
        const archivedRows = await adminUsersApi.list({ archived: true })
        archivedCount.value = archivedRows.length
      } catch {
        archivedCount.value = 0
      }
    }
  } finally {
    loading.value = false
  }
}

async function onDisable(row: AdminUserListItem) {
  const ok = await confirmDanger({
    title: `禁用 ${row.username}？`,
    content: '禁用后该账号无法登录后台；可在本页随时启用。',
    confirmText: '禁用',
  })
  if (!ok) return
  try {
    await adminUsersApi.disable(row.id)
    ElMessage.success('已禁用')
    await load()
  } catch {
    // 拦截器已 toast
  }
}

async function onEnable(row: AdminUserListItem) {
  await adminUsersApi.enable(row.id)
  ElMessage.success('已启用')
  await load()
}

watch(() => props.archived, () => load())
onMounted(load)
</script>

<style scoped>
.filters {
  display: flex;
  gap: 8px;
}
.dialog-tip {
  margin: 0;
  color: var(--el-text-color-secondary);
  font-size: 12px;
}
.pager {
  display: flex;
  justify-content: flex-end;
  margin-top: 12px;
}
</style>
