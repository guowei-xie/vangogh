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

  <TokenSecretDialog
    :model-value="showSecret"
    title="Token 明文（仅展示一次）"
    :token="result?.token ?? ''"
    :token-id="result?.token_id"
    :user-label="result?.user_label ?? ''"
    :install-channels="result?.install_channels ?? []"
    @saved="confirmSaved"
  />
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import type { FormInstance, FormRules } from 'element-plus'
import { ElMessage } from 'element-plus'
import { tokensApi, type CreateTokenResp } from '../../api/tokens'
import { rolePacksApi, type RolePackListItem } from '../../api/rolePacks'
import TokenSecretDialog from './TokenSecretDialog.vue'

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

function confirmSaved() {
  showSecret.value = false
  result.value = null
  router.push('/tokens')
}
</script>
