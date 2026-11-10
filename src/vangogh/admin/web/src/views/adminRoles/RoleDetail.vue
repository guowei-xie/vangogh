<template>
  <el-page-header @back="$router.push('/admin-roles')" content="后台角色详情" />

  <div v-if="detail" style="margin-top: 16px">
    <el-descriptions title="基本信息" border :column="2">
      <el-descriptions-item label="ID">{{ detail.id }}</el-descriptions-item>
      <el-descriptions-item label="code">{{ detail.code }}</el-descriptions-item>
      <el-descriptions-item label="名称">
        {{ detail.name }}
        <el-tag v-if="detail.builtin" type="warning" size="small" effect="plain" style="margin-left: 6px">
          内置
        </el-tag>
      </el-descriptions-item>
      <el-descriptions-item label="绑定用户数">{{ detail.user_count }}</el-descriptions-item>
      <el-descriptions-item label="创建时间">
        {{ formatDateTime(detail.created_at) }}（{{ detail.created_by || '—' }}）
      </el-descriptions-item>
      <el-descriptions-item label="更新时间">{{ formatDateTime(detail.updated_at) }}</el-descriptions-item>
    </el-descriptions>

    <el-card shadow="never" style="margin-top: 16px">
      <template #header>
        <span>编辑</span>
      </template>
      <el-alert
        v-if="detail.builtin"
        type="warning"
        :closable="false"
        show-icon
        title="内置角色由系统维护（权限集以代码常量为准，绑定角色运营时自动对齐），不可修改或删除。"
        style="margin-bottom: 12px"
      />
      <el-form label-width="120px">
        <el-form-item label="名称">
          <el-input v-model="editForm.name" :disabled="locked" />
        </el-form-item>
        <el-form-item label="描述">
          <el-input
            v-model="editForm.description"
            type="textarea"
            :rows="2"
            :disabled="locked"
          />
        </el-form-item>
        <el-form-item label="权限">
          <PermissionPicker v-model="editForm.permission_codes" :disabled="locked" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="saving" :disabled="locked" @click="onSave">
            保存
          </el-button>
          <el-button
            type="danger"
            :disabled="locked || detail.user_count > 0"
            @click="onDelete"
          >
            删除角色
          </el-button>
          <span v-if="!detail.builtin && detail.user_count > 0" class="hint">
            该角色仍有 {{ detail.user_count }} 个用户绑定，无法删除
          </span>
        </el-form-item>
      </el-form>
    </el-card>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { adminRolesApi, type AdminRoleDetail } from '../../api/adminRoles'
import { useAuthStore } from '../../stores/auth'
import PermissionPicker from '../../components/PermissionPicker.vue'
import { formatDateTime } from '../../utils/format'
import { confirmDanger } from '../../utils/confirmDanger'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const id = Number(route.params.id)
const detail = ref<AdminRoleDetail | null>(null)
const saving = ref(false)
const canWrite = computed(() => auth.hasPerm('admin_roles.write'))
// 编辑锁定：无写权限，或内置角色（由系统维护，禁止改/删）。
const locked = computed(() => !canWrite.value || !!detail.value?.builtin)

const editForm = reactive({
  name: '',
  description: '' as string,
  permission_codes: [] as string[],
})

async function load() {
  detail.value = await adminRolesApi.get(id)
  if (detail.value) {
    editForm.name = detail.value.name
    editForm.description = detail.value.description ?? ''
    editForm.permission_codes = [...detail.value.permission_codes]
  }
}

async function onSave() {
  saving.value = true
  try {
    detail.value = await adminRolesApi.patch(id, {
      name: editForm.name,
      description: editForm.description || null,
      permission_codes: editForm.permission_codes,
    })
    ElMessage.success('已保存')
  } catch {
    // 拦截器已 toast
  } finally {
    saving.value = false
  }
}

async function onDelete() {
  const ok = await confirmDanger({
    title: `删除角色 ${detail.value?.code}？`,
    content: '权限绑定会被一并清理；删除后不可恢复。',
    confirmText: '删除',
  })
  if (!ok) return
  try {
    await adminRolesApi.remove(id)
    ElMessage.success('已删除')
    router.push('/admin-roles')
  } catch {
    // 拦截器已 toast
  }
}

onMounted(load)
</script>

<style scoped>
.hint {
  margin-left: 8px;
  color: var(--ht-text-muted);
  font-size: var(--ht-font-size-xs);
}
</style>
