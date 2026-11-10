<template>
  <el-page-header @back="$router.push('/admin-users')" content="后台账号详情" />

  <div v-if="detail" style="margin-top: 16px">
    <el-descriptions title="基本信息" border :column="2">
      <el-descriptions-item label="ID">{{ detail.id }}</el-descriptions-item>
      <el-descriptions-item label="用户名">{{ detail.username }}</el-descriptions-item>
      <el-descriptions-item label="显示名">{{ detail.display_name }}</el-descriptions-item>
      <el-descriptions-item label="状态">
        <el-tag v-if="detail.status === 'active'" type="success" size="small">启用</el-tag>
        <el-tag v-else type="info" size="small">禁用</el-tag>
      </el-descriptions-item>
      <el-descriptions-item label="超管">
        <el-tag v-if="detail.is_super" type="warning" size="small" effect="plain">超管</el-tag>
        <span v-else style="color: #c0c4cc">否</span>
      </el-descriptions-item>
      <el-descriptions-item label="创建时间">
        {{ formatDateTime(detail.created_at) }}（{{ detail.created_by || '—' }}）
      </el-descriptions-item>
      <el-descriptions-item label="最近登录">
        {{ detail.last_login_at ? formatDateTime(detail.last_login_at) : '—' }}
      </el-descriptions-item>
      <el-descriptions-item label="更新时间">
        {{ formatDateTime(detail.updated_at) }}
      </el-descriptions-item>
      <el-descriptions-item label="本地登录密码">
        <el-tag v-if="detail.has_password" type="success" size="small" effect="plain">已设置</el-tag>
        <span v-else style="color: #c0c4cc">未设置（无法用本地账号登录）</span>
      </el-descriptions-item>
      <el-descriptions-item label="飞书 open_id">
        <span :style="detail.lark_open_id ? 'font-family: monospace' : 'color:#c0c4cc'">
          {{ detail.lark_open_id || '未绑定' }}
        </span>
      </el-descriptions-item>
      <el-descriptions-item label="飞书邮箱">{{ detail.lark_email || '—' }}</el-descriptions-item>
      <el-descriptions-item label="绑定角色包">
        <template v-if="detail.bound_role_pack">
          <router-link :to="`/role-packs/${detail.bound_role_pack.code}`">
            {{ detail.bound_role_pack.name }}（{{ detail.bound_role_pack.code }}）
          </router-link>
          <span class="hint">角色运营：仅可审批该角色包的反馈/素材，绑定在角色包详情页管理</span>
        </template>
        <span v-else style="color: #c0c4cc">—</span>
      </el-descriptions-item>
    </el-descriptions>

    <el-card shadow="never" style="margin-top: 16px">
      <template #header>
        <span>编辑</span>
      </template>
      <el-form label-width="120px">
        <el-form-item label="显示名">
          <el-input v-model="editForm.display_name" :disabled="!canWrite" />
        </el-form-item>
        <el-form-item label="超级管理员">
          <el-switch v-model="editForm.is_super" :disabled="!canWrite || isSelfAndSuper" />
          <span v-if="isSelfAndSuper" class="hint">不允许收回当前登录账号的超管。</span>
        </el-form-item>
        <el-form-item label="绑定角色">
          <el-select
            v-model="editForm.role_codes"
            multiple
            filterable
            placeholder="选择该账号绑定的角色"
            style="width: 100%"
            :disabled="!canWrite || editForm.is_super"
            :loading="rolesLoading"
          >
            <el-option
              v-for="r in roles"
              :key="r.code"
              :label="`${r.name}（${r.code}）${isLockedBuiltin(r) ? ' — 由角色包绑定自动挂载' : ''}`"
              :value="r.code"
              :disabled="isLockedBuiltin(r)"
            />
          </el-select>
          <span v-if="detail.bound_role_pack" class="hint">
            「角色运营」由角色包绑定自动挂载，解绑角色包后自动移除，此处不可手动摘除。
          </span>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="saving" :disabled="!canWrite" @click="onSave">
            保存
          </el-button>
          <el-button :disabled="!canResetPassword" @click="openPassword">
            {{ detail.has_password ? '重置密码' : '设置密码' }}
          </el-button>
          <el-button :disabled="!canWrite" @click="openRebind">重绑飞书身份</el-button>
          <el-button
            v-if="detail.status === 'active'"
            type="danger"
            :disabled="!canWrite || isSelf"
            @click="onDisable"
          >
            禁用
          </el-button>
          <el-button v-else type="primary" :disabled="!canWrite" @click="onEnable">
            启用
          </el-button>
        </el-form-item>
      </el-form>
    </el-card>

    <el-card shadow="never" style="margin-top: 16px">
      <template #header>
        <span>生效权限（已展开角色 → 权限码）</span>
      </template>
      <div v-if="detail.permission_codes.length" class="perm-tags">
        <el-tag
          v-for="c in detail.permission_codes"
          :key="c"
          size="small"
          style="margin: 2px 4px 2px 0; font-family: monospace"
        >{{ c }}</el-tag>
      </div>
      <el-empty v-else description="未配置任何权限" />
    </el-card>

    <el-card shadow="never" style="margin-top: 16px">
      <template #header>
        <div class="card-head">
          <span>个人访问令牌（PAT）</span>
          <el-button
            type="primary"
            size="small"
            :disabled="!canWrite"
            @click="openIssue"
          >
            签发令牌
          </el-button>
        </div>
      </template>
      <p class="hint" style="margin: 0 0 12px">
        供该账号在运营技能等 headless 客户端 Bearer 调后台，权限等同其后台账号。明文仅签发时展示一次。
      </p>
      <el-table v-loading="patLoading" :data="pats" size="small">
        <el-table-column prop="id" label="ID" width="64" />
        <el-table-column label="标签" min-width="140">
          <template #default="{ row }">{{ row.label || '—' }}</template>
        </el-table-column>
        <el-table-column label="有效期" min-width="160">
          <template #default="{ row }">{{ row.expires_at ? formatDateTime(row.expires_at) : '永久' }}</template>
        </el-table-column>
        <el-table-column label="最近使用" min-width="160">
          <template #default="{ row }">{{ row.last_used_at ? formatDateTime(row.last_used_at) : '—' }}</template>
        </el-table-column>
        <el-table-column label="操作" width="90" fixed="right">
          <template #default="{ row }">
            <el-button link type="danger" :disabled="!canWrite" @click="onRevoke(row)">撤销</el-button>
          </template>
        </el-table-column>
        <template #empty>暂无在用令牌</template>
      </el-table>
    </el-card>
  </div>

  <el-dialog
    v-model="passwordOpen"
    :title="detail?.has_password ? '重置本地登录密码' : '设置本地登录密码'"
    width="440"
    :close-on-click-modal="false"
  >
    <el-alert
      type="info"
      :closable="false"
      show-icon
      :title="isSelf ? '保存后你当前的登录会话会失效，需要用新密码重新登录。' : '保存后该账号所有已登录会话立即失效（个人访问令牌不受影响）。'"
      style="margin-bottom: 12px"
    />
    <el-form label-width="88px" @submit.prevent>
      <el-form-item label="新密码">
        <el-input
          v-model="passwordForm.password"
          type="password"
          show-password
          autocomplete="new-password"
          placeholder="至少 8 位"
        />
      </el-form-item>
      <el-form-item label="确认密码">
        <el-input
          v-model="passwordForm.confirm"
          type="password"
          show-password
          autocomplete="new-password"
        />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="passwordOpen = false">取消</el-button>
      <el-button type="primary" :loading="passwordSaving" @click="onSavePassword">保存</el-button>
    </template>
  </el-dialog>

  <el-dialog v-model="rebindOpen" title="重绑 / 解绑飞书身份" width="480" :close-on-click-modal="false">
    <el-alert
      type="info"
      :closable="false"
      show-icon
      title="填入该员工的飞书 open_id 后，其可用飞书直接登录本账号；两项都留空即解绑（之后无法飞书登录）。"
      style="margin-bottom: 12px"
    />
    <el-form label-width="110px">
      <el-form-item label="飞书 open_id">
        <el-input v-model="rebindForm.lark_open_id" placeholder="留空 = 解绑" />
      </el-form-item>
      <el-form-item label="飞书邮箱">
        <el-input v-model="rebindForm.lark_email" placeholder="可选" />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="rebindOpen = false">取消</el-button>
      <el-button type="primary" :loading="rebinding" @click="onRebind">保存</el-button>
    </template>
  </el-dialog>

  <el-dialog v-model="issueOpen" title="签发个人访问令牌" width="440" :close-on-click-modal="false">
    <el-form label-position="top">
      <el-form-item label="标签（可选，便于识别用途）">
        <el-input v-model="issueForm.label" placeholder="如：运营技能 / 我的笔记本" />
      </el-form-item>
      <el-form-item label="有效期（天，留空 = 永久，不建议）">
        <el-input-number v-model="issueForm.expires_in_days" :min="1" :max="3650" />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="issueOpen = false">取消</el-button>
      <el-button type="primary" :loading="issuing" @click="doIssue">签发</el-button>
    </template>
  </el-dialog>

  <el-dialog v-model="secretOpen" title="令牌已签发（仅显示一次）" width="480" :close-on-click-modal="false">
    <el-alert
      type="warning"
      :closable="false"
      show-icon
      title="请立即复制保存。关闭后无法再次查看，遗失需重新签发。"
      style="margin-bottom: 12px"
    />
    <el-input v-model="secret" readonly>
      <template #append>
        <el-button @click="copySecret">复制</el-button>
      </template>
    </el-input>
    <template #footer>
      <el-button type="primary" @click="closeSecret">我已保存</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { adminUsersApi, type AdminUserDetail } from '../../api/adminUsers'
import { adminRolesApi, type AdminRoleListItem } from '../../api/adminRoles'
import { adminTokensApi, type PatListItem } from '../../api/adminTokens'
import { useAuthStore } from '../../stores/auth'
import { formatDateTime } from '../../utils/format'
import { confirmDanger } from '../../utils/confirmDanger'
import { copyText } from '../../utils/clipboard'

const route = useRoute()
const auth = useAuthStore()
const id = Number(route.params.id)
const detail = ref<AdminUserDetail | null>(null)
const saving = ref(false)
const canWrite = computed(() => auth.hasPerm('admin_users.write'))
const isSelf = computed(() => detail.value?.id === auth.session?.user_id)
const isSelfAndSuper = computed(() => isSelf.value && !!detail.value?.is_super)
// 重置超管的密码需当前操作者也是超管（后端同样校验）。
const canResetPassword = computed(
  () => canWrite.value && (!detail.value?.is_super || auth.isSuper),
)

const router = useRouter()
const passwordOpen = ref(false)
const passwordSaving = ref(false)
const passwordForm = reactive({ password: '', confirm: '' })

function openPassword() {
  passwordForm.password = ''
  passwordForm.confirm = ''
  passwordOpen.value = true
}

async function onSavePassword() {
  if (passwordForm.password.length < 8) {
    ElMessage.warning('密码至少 8 位')
    return
  }
  if (passwordForm.password !== passwordForm.confirm) {
    ElMessage.warning('两次输入的密码不一致')
    return
  }
  passwordSaving.value = true
  try {
    await adminUsersApi.resetPassword(id, passwordForm.password)
    passwordOpen.value = false
    if (isSelf.value) {
      ElMessage.success('密码已更新，请重新登录')
      auth.clear()
      void router.push('/login')
      return
    }
    ElMessage.success('密码已更新')
    await load()
  } catch {
    // 拦截器已 toast
  } finally {
    passwordSaving.value = false
  }
}

const editForm = reactive({
  display_name: '',
  is_super: false,
  role_codes: [] as string[],
})

const roles = ref<AdminRoleListItem[]>([])
const rolesLoading = ref(false)

// 账号存在角色包绑定时锁定内置角色——由绑定动作自动挂/卸，前端禁止手动摘除。
// builtin 标志由后端下发（GET /admin-roles），不在前端复刻角色 code。
function isLockedBuiltin(r: AdminRoleListItem): boolean {
  return r.builtin && detail.value?.bound_role_pack != null
}

const rebindOpen = ref(false)
const rebinding = ref(false)
const rebindForm = reactive({ lark_open_id: '', lark_email: '' })

const pats = ref<PatListItem[]>([])
const patLoading = ref(false)
const issueOpen = ref(false)
const issuing = ref(false)
const issueForm = reactive<{ label: string; expires_in_days: number | undefined }>({
  label: '',
  expires_in_days: 90,
})
const secretOpen = ref(false)
const secret = ref('')

async function load() {
  detail.value = await adminUsersApi.get(id)
  if (detail.value) {
    editForm.display_name = detail.value.display_name
    editForm.is_super = detail.value.is_super
    editForm.role_codes = [...detail.value.role_codes]
  }
}

async function loadPats() {
  patLoading.value = true
  try {
    pats.value = await adminTokensApi.list(id)
  } finally {
    patLoading.value = false
  }
}

function openIssue() {
  issueForm.label = ''
  issueForm.expires_in_days = 90
  issueOpen.value = true
}

async function doIssue() {
  issuing.value = true
  try {
    const resp = await adminTokensApi.create(id, {
      label: issueForm.label || null,
      expires_in_days: issueForm.expires_in_days ?? null,
    })
    issueOpen.value = false
    secret.value = resp.token
    secretOpen.value = true
    await loadPats()
  } finally {
    issuing.value = false
  }
}

async function copySecret() {
  try {
    await copyText(secret.value)
    ElMessage.success('已复制')
  } catch {
    ElMessage.warning('复制失败，请手动选择复制')
  }
}

function closeSecret() {
  secretOpen.value = false
  secret.value = ''
}

async function onRevoke(row: PatListItem) {
  try {
    await ElMessageBox.confirm(`确认撤销令牌 #${row.id}（${row.label || '无标签'}）？`, '撤销令牌', {
      type: 'warning',
    })
  } catch {
    return
  }
  await adminTokensApi.revoke(id, row.id)
  ElMessage.success('已撤销')
  await loadPats()
}

watch(
  () => editForm.is_super,
  (v) => {
    if (v) editForm.role_codes = []
  },
)

async function loadRoles() {
  rolesLoading.value = true
  try {
    roles.value = await adminRolesApi.list()
  } finally {
    rolesLoading.value = false
  }
}

async function onSave() {
  saving.value = true
  try {
    detail.value = await adminUsersApi.patch(id, {
      display_name: editForm.display_name,
      is_super: editForm.is_super,
      role_codes: editForm.is_super ? [] : editForm.role_codes,
    })
    ElMessage.success('已保存')
  } catch {
    // 拦截器已 toast
  } finally {
    saving.value = false
  }
}

function openRebind() {
  rebindForm.lark_open_id = detail.value?.lark_open_id ?? ''
  rebindForm.lark_email = detail.value?.lark_email ?? ''
  rebindOpen.value = true
}

async function onRebind() {
  rebinding.value = true
  try {
    detail.value = await adminUsersApi.rebindLark(id, {
      lark_open_id: rebindForm.lark_open_id || null,
      lark_email: rebindForm.lark_email || null,
    })
    ElMessage.success(rebindForm.lark_open_id ? '已重绑飞书身份' : '已解绑飞书身份')
    rebindOpen.value = false
  } catch {
    // 拦截器已 toast
  } finally {
    rebinding.value = false
  }
}

async function onDisable() {
  const ok = await confirmDanger({
    title: `禁用 ${detail.value?.username}？`,
    content: '禁用后该账号无法登录后台；可在本页随时启用。',
    confirmText: '禁用',
  })
  if (!ok) return
  await adminUsersApi.disable(id)
  ElMessage.success('已禁用')
  await load()
}

async function onEnable() {
  await adminUsersApi.enable(id)
  ElMessage.success('已启用')
  await load()
}

onMounted(() => Promise.all([load(), loadRoles(), loadPats()]))
</script>

<style scoped>
.hint {
  margin-left: 8px;
  color: var(--ht-text-muted);
  font-size: var(--ht-font-size-xs);
}
.perm-tags {
  max-height: 240px;
  overflow-y: auto;
}
.card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
</style>
