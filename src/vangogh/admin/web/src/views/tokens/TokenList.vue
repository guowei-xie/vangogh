<template>
  <div class="page-toolbar">
    <div class="filters">
      <el-tag v-if="archived" size="small" type="info" effect="dark" round>已归档</el-tag>
      <el-input
        v-model="filter"
        placeholder="按 user_label 搜索"
        style="width: 220px"
        clearable
        :prefix-icon="Search"
        @keyup.enter="load"
        @clear="load"
      />
      <el-select
        v-if="archived"
        v-model="statusFilter"
        placeholder="所有归档状态"
        clearable
        style="width: 140px"
      >
        <el-option label="已吊销" value="revoked" />
        <el-option label="已过期" value="expired" />
      </el-select>
      <el-select
        v-else
        v-model="expiringFilter"
        placeholder="过期窗口"
        clearable
        style="width: 160px"
      >
        <el-option label="未来 7 天到期" value="7" />
        <el-option label="未来 30 天到期" value="30" />
        <el-option label="已过期" value="overdue" />
      </el-select>
    </div>
    <div>
      <el-button @click="load">刷新</el-button>
      <el-button
        v-if="!archived"
        plain
        @click="$router.push('/tokens/archived')"
      >
        归档 {{ archivedCount > 0 ? `(${archivedCount})` : '' }}
      </el-button>
      <el-button v-else plain @click="$router.push('/tokens')">返回在用</el-button>
      <el-button v-if="!archived" type="primary" @click="$router.push('/tokens/create')">
        新建 Token
      </el-button>
    </div>
  </div>

  <el-table :data="visibleRows" v-loading="loading" border>
    <el-table-column prop="id" label="ID" width="80" />
    <el-table-column prop="user_label" label="user_label" min-width="160" />
    <el-table-column label="状态" width="110">
      <template #default="{ row }">
        <StatusTag :status="row.status" kind="token" />
      </template>
    </el-table-column>
    <el-table-column label="已绑定角色包" min-width="240">
      <template #default="{ row }">
        <span v-if="!row.role_pack_codes?.length" style="color: #c0c4cc">—</span>
        <template v-else>
          <el-tooltip
            v-for="code in row.role_pack_codes"
            :key="code"
            :content="code"
            placement="top"
          >
            <el-tag
              size="small"
              style="margin-right: 4px; margin-bottom: 2px; cursor: default"
            >{{ nameOf(code) }}</el-tag>
          </el-tooltip>
        </template>
      </template>
    </el-table-column>
    <el-table-column prop="oa_ref" label="审批单号" width="160" />
    <el-table-column label="过期时间" width="220">
      <template #default="{ row }">
        <span v-if="!row.expires_at" style="color: #c0c4cc">永久</span>
        <span v-else :class="expiringClass(row.expires_at)">
          {{ formatDateTime(row.expires_at) }}
        </span>
        <el-button
          v-if="!archived && row.status === 'active'"
          link
          type="primary"
          size="small"
          style="margin-left: 6px"
          @click="openExpires(row)"
        >
          修改
        </el-button>
      </template>
    </el-table-column>
    <el-table-column label="创建时间" width="170">
      <template #default="{ row }">
        {{ formatDateTime(row.created_at) }}
      </template>
    </el-table-column>
    <el-table-column label="操作" width="290" fixed="right">
      <template #default="{ row }">
        <el-button link type="primary" @click="$router.push(`/tokens/${row.id}`)">
          详情
        </el-button>
        <el-button
          v-if="!archived"
          link
          type="primary"
          @click="openBind(row)"
        >
          管理角色
        </el-button>
        <el-button
          v-if="!archived"
          link
          type="warning"
          :disabled="row.status !== 'active'"
          @click="onRegenerateClick(row)"
        >
          重置 Token
        </el-button>
        <el-button
          v-if="!archived"
          link
          type="danger"
          :disabled="row.status !== 'active'"
          @click="onRevokeClick(row)"
        >
          吊销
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

  <el-dialog
    v-model="regenOpen"
    title="新 Token 明文（仅展示一次）"
    width="540"
    :close-on-click-modal="false"
    :show-close="false"
  >
    <el-alert
      title="此 token 只显示一次，关闭后无法找回。请妥善保管。"
      type="warning"
      :closable="false"
      style="margin-bottom: 12px"
    />
    <div class="json-block" style="word-break: break-all; font-family: monospace; background: #f5f7fa; padding: 12px; border-radius: 4px">
      {{ regenToken }}
    </div>
    <div style="margin-top: 12px; color: #909399; font-size: 12px">
      token_id = {{ regenRow?.id }} ｜ user_label = {{ regenRow?.user_label }}
    </div>
    <template #footer>
      <el-button @click="copyRegenToken">复制</el-button>
      <el-button type="primary" @click="regenOpen = false">我已保存</el-button>
    </template>
  </el-dialog>

  <el-dialog
    v-model="expiresOpen"
    :title="`修改有效期 — ${expiresRow?.user_label ?? ''}`"
    width="480"
    destroy-on-close
  >
    <el-form label-width="100px">
      <el-form-item label="永久有效">
        <el-switch v-model="expiresPermanent" />
      </el-form-item>
      <el-form-item label="过期时间">
        <el-date-picker
          v-model="expiresValue"
          type="datetime"
          placeholder="选择过期时间"
          :disabled="expiresPermanent"
          :disabled-date="(d: Date) => d.getTime() < Date.now() - 86400000"
          style="width: 100%"
        />
        <div style="color: #909399; font-size: 12px; margin-top: 4px">
          当前：{{ expiresRow?.expires_at ? formatDateTime(expiresRow.expires_at) : '永久' }}
        </div>
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="expiresOpen = false">取消</el-button>
      <el-button type="primary" :loading="expiresSaving" @click="onSaveExpires">
        保存
      </el-button>
    </template>
  </el-dialog>

  <el-dialog v-model="bindOpen" title="管理绑定角色" width="520" destroy-on-close>
    <el-alert
      type="info"
      :closable="false"
      title="保存即为最终结果：清空选中即解绑，新增选中即绑定。"
      style="margin-bottom: 12px"
    />
    <el-form label-width="100px">
      <el-form-item label="Token">
        <span style="font-weight: 500">{{ bindRow?.user_label }}</span>
        <span style="margin-left: 8px; color: #909399; font-size: 12px">ID={{ bindRow?.id }}</span>
      </el-form-item>
      <el-form-item label="绑定角色">
        <el-select
          v-model="bindSelection"
          multiple
          filterable
          placeholder="选择该 token 应绑定的角色包"
          style="width: 100%"
          :loading="rolePacksLoading"
        >
          <el-option
            v-for="rp in allRolePacks"
            :key="rp.code"
            :label="`${rp.name}（${rp.code}）`"
            :value="rp.code"
          />
        </el-select>
      </el-form-item>
      <el-form-item label="审批单号">
        <el-input v-model="bindOa" placeholder="可选，仅作为新增绑定的关联审批单号" />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="bindOpen = false">取消</el-button>
      <el-button type="primary" :loading="binding" @click="onSaveBindings">
        保存
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Search } from '@element-plus/icons-vue'
import { tokensApi, type TokenListItem } from '../../api/tokens'
import { rolePacksApi, type RolePackListItem } from '../../api/rolePacks'
import { copyText } from '../../utils/clipboard'
import StatusTag from '../../components/StatusTag.vue'
import { formatDateTime, daysUntil } from '../../utils/format'
import { confirmDanger } from '../../utils/confirmDanger'
import { useClientPagination } from '../../composables/useClientPagination'

const props = defineProps<{ archived?: boolean }>()

const rows = ref<TokenListItem[]>([])
const loading = ref(false)
const filter = ref('')
const statusFilter = ref<string>('')
const expiringFilter = ref<string>('')
const archivedCount = ref(0)

const filteredRows = computed(() => {
  return rows.value.filter((r) => {
    if (statusFilter.value && r.status !== statusFilter.value) return false
    if (expiringFilter.value) {
      const d = daysUntil(r.expires_at)
      if (expiringFilter.value === 'overdue' && (d === null || d >= 0)) return false
      if (expiringFilter.value === '7' && (d === null || d < 0 || d > 7)) return false
      if (expiringFilter.value === '30' && (d === null || d < 0 || d > 30)) return false
    }
    return true
  })
})

const { page, pageSize, visibleRows, resetToFirstPage } = useClientPagination(filteredRows)

watch([statusFilter, expiringFilter], resetToFirstPage)

const regenOpen = ref(false)
const regenToken = ref('')
const regenRow = ref<TokenListItem | null>(null)

const bindOpen = ref(false)
const bindRow = ref<TokenListItem | null>(null)
const bindSelection = ref<string[]>([])
const bindOa = ref('')
const binding = ref(false)

const expiresOpen = ref(false)
const expiresRow = ref<TokenListItem | null>(null)
const expiresValue = ref<Date | null>(null)
const expiresPermanent = ref(false)
const expiresSaving = ref(false)

const allRolePacks = ref<RolePackListItem[]>([])
const rolePacksLoading = ref(false)

const rolePackNameMap = computed<Record<string, string>>(() =>
  Object.fromEntries(allRolePacks.value.map((rp) => [rp.code, rp.name])),
)

function nameOf(code: string): string {
  return rolePackNameMap.value[code] ?? code
}

function expiringClass(expiresAt: string): string {
  const d = daysUntil(expiresAt)
  if (d === null) return ''
  if (d < 0) return 'expiring-overdue'
  if (d <= 7) return 'expiring-soon'
  return ''
}

async function load() {
  loading.value = true
  try {
    rows.value = await tokensApi.list({
      userLabel: filter.value || undefined,
      archived: props.archived ? true : undefined,
    })
    page.value = 1
    if (!props.archived) {
      try {
        const archivedRows = await tokensApi.list({ archived: true })
        archivedCount.value = archivedRows.length
      } catch {
        archivedCount.value = 0
      }
    }
  } finally {
    loading.value = false
  }
}

async function loadRolePacks() {
  if (allRolePacks.value.length) return
  rolePacksLoading.value = true
  try {
    allRolePacks.value = await rolePacksApi.list()
  } finally {
    rolePacksLoading.value = false
  }
}

async function onRegenerateClick(row: TokenListItem) {
  const ok = await confirmDanger({
    title: `重置 ${row.user_label} 的 Token？`,
    content: ['原 token 将立即失效，使用旧 token 的客户端会被拒绝。', '新 token 仅显示一次，请妥善保管。'],
    confirmText: '重置 Token',
  })
  if (!ok) return
  try {
    const res = await tokensApi.regenerate(row.id)
    regenRow.value = row
    regenToken.value = res.token
    regenOpen.value = true
  } catch {
    // 拦截器已 toast
  }
}

async function copyRegenToken() {
  if (!regenToken.value) return
  try {
    await copyText(regenToken.value)
    ElMessage.success('已复制到剪贴板')
  } catch {
    ElMessage.error('复制失败，请手动选中文本复制')
  }
}

async function onRevokeClick(row: TokenListItem) {
  const ok = await confirmDanger({
    title: `吊销 ${row.user_label} 的 Token？`,
    content: [
      '吊销后该 token 立即失效，且不可恢复。',
      'user_label 全局唯一——吊销后无法再为该用户发放新 token。',
      '若只是想换一串明文（如疑似泄露），请改用同一行的「重置 Token」。',
    ],
    confirmText: '立即吊销',
  })
  if (!ok) return
  try {
    const res = await tokensApi.revoke(row.id)
    ElMessage.success(`已吊销 ${res.user_label} 的 token`)
    await load()
  } catch {
    // 拦截器已 toast
  }
}

function openExpires(row: TokenListItem) {
  expiresRow.value = row
  expiresValue.value = row.expires_at ? new Date(row.expires_at) : null
  expiresPermanent.value = !row.expires_at
  expiresOpen.value = true
}

async function onSaveExpires() {
  if (!expiresRow.value) return
  if (!expiresPermanent.value && !expiresValue.value) {
    ElMessage.warning('请选择过期时间，或开启"永久有效"')
    return
  }
  const payload: string | null = expiresPermanent.value
    ? null
    : expiresValue.value!.toISOString()
  expiresSaving.value = true
  try {
    const res = await tokensApi.updateExpires(expiresRow.value.id, payload)
    const row = rows.value.find((r) => r.id === expiresRow.value!.id)
    if (row) row.expires_at = res.expires_at
    ElMessage.success(payload ? '已更新有效期' : '已设为永久有效')
    expiresOpen.value = false
  } finally {
    expiresSaving.value = false
  }
}

function openBind(row: TokenListItem) {
  bindRow.value = row
  bindSelection.value = [...(row.role_pack_codes ?? [])]
  bindOa.value = ''
  bindOpen.value = true
}

async function onSaveBindings() {
  if (!bindRow.value) return
  binding.value = true
  try {
    const res = await tokensApi.replaceRoles(
      bindRow.value.id,
      [...bindSelection.value],
      bindOa.value || undefined,
    )
    const row = rows.value.find((r) => r.id === bindRow.value!.id)
    if (row) row.role_pack_codes = [...bindSelection.value]
    if (!res.added && !res.removed) {
      ElMessage.info('未做变更')
    } else {
      ElMessage.success(`已保存（+${res.added} / -${res.removed} / 不变 ${res.unchanged}）`)
    }
    bindOpen.value = false
  } finally {
    binding.value = false
  }
}

watch(() => props.archived, () => load())
onMounted(() => Promise.all([load(), loadRolePacks()]))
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
.expiring-soon {
  color: #e6a23c;
  font-weight: 500;
}
.expiring-overdue {
  color: #f56c6c;
  font-weight: 500;
}
</style>
