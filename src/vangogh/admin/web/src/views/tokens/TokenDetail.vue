<template>
  <el-page-header @back="$router.push('/tokens')" :content="`Token 详情 — ${detail?.user_label ?? id}`" />

  <div v-if="loading" style="text-align: center; padding: 40px">加载中...</div>

  <template v-else-if="detail">
    <el-descriptions border :column="2" style="margin-top: 16px">
      <el-descriptions-item label="user_label">{{ detail.user_label }}</el-descriptions-item>
      <el-descriptions-item label="ID">{{ detail.id }}</el-descriptions-item>
      <el-descriptions-item label="状态">
        <StatusTag :status="detail.status" kind="token" />
      </el-descriptions-item>
      <el-descriptions-item label="审批单号">{{ detail.oa_ref || '—' }}</el-descriptions-item>
      <el-descriptions-item label="创建时间">{{ formatDateTime(detail.created_at) }}</el-descriptions-item>
      <el-descriptions-item label="过期时间">
        <span v-if="!detail.expires_at" style="color: #c0c4cc">永久</span>
        <span v-else>{{ formatDateTime(detail.expires_at) }}</span>
        <el-button
          v-if="detail.status === 'active'"
          link
          type="primary"
          size="small"
          style="margin-left: 8px"
          @click="openExpires"
        >
          修改
        </el-button>
      </el-descriptions-item>
    </el-descriptions>

    <el-dialog
      v-model="expiresOpen"
      :title="`修改有效期 — ${detail.user_label}`"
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
            当前：{{ detail.expires_at ? formatDateTime(detail.expires_at) : '永久' }}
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

    <h3 style="margin-top: 24px">已绑定角色包</h3>
    <el-alert
      type="info"
      :closable="false"
      title="只读视图：修改 pin 请到角色包详情页的『指派用户』抽屉。"
      style="margin: 8px 0 12px"
    />
    <el-table
      v-if="detail.role_packs.length"
      :data="detail.role_packs"
      border
      size="small"
    >
      <el-table-column prop="code" label="code" min-width="180" />
      <el-table-column prop="name" label="名称" min-width="180" />
      <el-table-column label="pinned_version" width="180">
        <template #default="{ row }">
          <el-tag v-if="row.pinned_version" type="warning" size="small">
            {{ row.pinned_version }}
          </el-tag>
          <span v-else style="color: #c0c4cc">—（跟随发布版本）</span>
        </template>
      </el-table-column>
      <el-table-column label="current_version（发布中）" width="200">
        <template #default="{ row }">
          <el-tag v-if="row.current_version" type="success" size="small">
            {{ row.current_version }}
          </el-tag>
          <span v-else style="color: #c0c4cc">未发布</span>
        </template>
      </el-table-column>
      <el-table-column label="生效版本" width="160">
        <template #default="{ row }">
          <span v-if="row.effective_version">
            {{ row.effective_version }}
            <el-tooltip
              v-if="row.pinned_version && row.current_version && row.pinned_version !== row.current_version"
              content="pinned 版本落后/超前于当前发布版本"
              placement="top"
            >
              <el-tag type="warning" size="small" style="margin-left: 6px">不同步</el-tag>
            </el-tooltip>
          </span>
          <span v-else style="color: #f56c6c">无可用版本</span>
        </template>
      </el-table-column>
      <el-table-column label="" width="100">
        <template #default="{ row }">
          <el-button link type="primary" @click="goRolePack(row.code)">查看</el-button>
        </template>
      </el-table-column>
    </el-table>
    <p v-else style="color: #909399">该 token 当前未绑定任何角色包</p>
  </template>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { tokensApi, type TokenDetail } from '../../api/tokens'
import StatusTag from '../../components/StatusTag.vue'
import { formatDateTime } from '../../utils/format'

const route = useRoute()
const router = useRouter()
const id = Number(route.params.id)

const detail = ref<TokenDetail | null>(null)
const loading = ref(false)

const expiresOpen = ref(false)
const expiresValue = ref<Date | null>(null)
const expiresPermanent = ref(false)
const expiresSaving = ref(false)

function openExpires() {
  if (!detail.value) return
  expiresValue.value = detail.value.expires_at
    ? new Date(detail.value.expires_at)
    : null
  expiresPermanent.value = !detail.value.expires_at
  expiresOpen.value = true
}

async function onSaveExpires() {
  if (!detail.value) return
  if (!expiresPermanent.value && !expiresValue.value) {
    ElMessage.warning('请选择过期时间，或开启"永久有效"')
    return
  }
  const payload: string | null = expiresPermanent.value
    ? null
    : expiresValue.value!.toISOString()
  expiresSaving.value = true
  try {
    const res = await tokensApi.updateExpires(detail.value.id, payload)
    detail.value.expires_at = res.expires_at
    ElMessage.success(payload ? '已更新有效期' : '已设为永久有效')
    expiresOpen.value = false
  } finally {
    expiresSaving.value = false
  }
}

function goRolePack(code: string) {
  router.push(`/role-packs/${code}`)
}

onMounted(async () => {
  loading.value = true
  try {
    detail.value = await tokensApi.get(id)
  } catch {
    // 拦截器已 toast
  } finally {
    loading.value = false
  }
})
</script>
