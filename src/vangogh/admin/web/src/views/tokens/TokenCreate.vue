<template>
  <el-card>
    <el-form
      ref="formRef"
      :model="form"
      :rules="rules"
      label-width="120px"
      style="max-width: 640px"
    >
      <el-form-item label="user_label" prop="user_label">
        <el-input v-model="form.user_label" placeholder="如 user_alice" />
      </el-form-item>
      <el-form-item label="角色包">
        <el-select
          v-model="form.role_pack_codes"
          multiple
          filterable
          placeholder="选择要绑定的角色包（可选）"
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
        <el-input v-model="form.oa_ref" placeholder="可选" />
      </el-form-item>
      <el-form-item label="有效期 (天)">
        <el-input-number v-model="form.expires_in_days" :min="1" :max="3650" />
      </el-form-item>
      <el-form-item>
        <el-button type="primary" :loading="loading" @click="submit">
          创建
        </el-button>
        <el-button @click="$router.push('/tokens')">返回</el-button>
      </el-form-item>
    </el-form>
  </el-card>

  <el-dialog
    v-model="showSecret"
    title="Token 明文（仅展示一次）"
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
    <div class="json-block">{{ result?.token }}</div>
    <div style="margin-top: 12px; color: #909399; font-size: 12px">
      token_id = {{ result?.token_id }} ｜ user_label = {{ result?.user_label }}
    </div>
    <template #footer>
      <el-button @click="copyToken">复制</el-button>
      <el-button type="primary" @click="confirmSaved">我已保存</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import type { FormInstance, FormRules } from 'element-plus'
import { ElMessage } from 'element-plus'
import { tokensApi, type CreateTokenResp } from '../../api/tokens'
import { rolePacksApi, type RolePackListItem } from '../../api/rolePacks'
import { copyText } from '../../utils/clipboard'

const router = useRouter()
const formRef = ref<FormInstance>()
const loading = ref(false)
const showSecret = ref(false)
const result = ref<CreateTokenResp | null>(null)

const allRolePacks = ref<RolePackListItem[]>([])
const rolePacksLoading = ref(false)

const form = reactive({
  user_label: '',
  role_pack_codes: [] as string[],
  oa_ref: '',
  expires_in_days: 90,
})

const rules: FormRules = {
  user_label: [{ required: true, message: '必填', trigger: 'blur' }],
}

async function loadRolePacks() {
  rolePacksLoading.value = true
  try {
    allRolePacks.value = await rolePacksApi.list()
  } finally {
    rolePacksLoading.value = false
  }
}

onMounted(loadRolePacks)

async function submit() {
  const ok = await formRef.value?.validate().catch(() => false)
  if (!ok) return
  loading.value = true
  try {
    result.value = await tokensApi.create({
      user_label: form.user_label,
      role_pack_codes: form.role_pack_codes,
      oa_ref: form.oa_ref || null,
      expires_in_days: form.expires_in_days,
    })
    if (!result.value.new_token) {
      ElMessage.success('已为既有 token 追加角色绑定（未生成新 token）')
      router.push('/tokens')
      return
    }
    showSecret.value = true
  } finally {
    loading.value = false
  }
}

async function copyToken() {
  if (!result.value?.token) return
  try {
    await copyText(result.value.token)
    ElMessage.success('已复制到剪贴板')
  } catch {
    ElMessage.error('复制失败，请手动选中文本复制')
  }
}

function confirmSaved() {
  showSecret.value = false
  result.value = null
  router.push('/tokens')
}
</script>
