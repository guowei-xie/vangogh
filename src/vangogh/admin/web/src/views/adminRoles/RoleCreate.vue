<template>
  <el-page-header @back="$router.push('/admin-roles')" content="新建后台角色" />

  <el-card shadow="never" style="margin-top: 16px">
    <el-form ref="formRef" :model="form" :rules="rules" label-width="120px">
      <el-form-item label="code" prop="code">
        <el-input v-model="form.code" placeholder="小写字母开头，可含字母/数字/_" />
      </el-form-item>
      <el-form-item label="名称" prop="name">
        <el-input v-model="form.name" placeholder="角色显示名" />
      </el-form-item>
      <el-form-item label="描述">
        <el-input v-model="form.description" type="textarea" :rows="2" />
      </el-form-item>
      <el-form-item label="权限">
        <PermissionPicker v-model="form.permission_codes" />
      </el-form-item>
      <el-form-item>
        <el-button type="primary" :loading="submitting" @click="onSubmit">
          创建角色
        </el-button>
        <el-button @click="$router.push('/admin-roles')">取消</el-button>
      </el-form-item>
    </el-form>
  </el-card>
</template>

<script setup lang="ts">
import { reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import type { FormInstance, FormRules } from 'element-plus'
import { ElMessage } from 'element-plus'
import { adminRolesApi } from '../../api/adminRoles'
import PermissionPicker from '../../components/PermissionPicker.vue'

const router = useRouter()
const formRef = ref<FormInstance>()
const submitting = ref(false)

const form = reactive({
  code: '',
  name: '',
  description: '',
  permission_codes: [] as string[],
})

const rules: FormRules = {
  code: [
    { required: true, message: '请输入 code', trigger: 'blur' },
    {
      pattern: /^[a-z][a-z0-9_]{1,63}$/,
      message: '2-64 字符，小写字母开头，仅字母/数字/_',
      trigger: 'blur',
    },
  ],
  name: [{ required: true, message: '请输入名称', trigger: 'blur' }],
}

async function onSubmit() {
  const ok = await formRef.value?.validate().catch(() => false)
  if (!ok) return
  submitting.value = true
  try {
    const role = await adminRolesApi.create({
      code: form.code,
      name: form.name,
      description: form.description || null,
      permission_codes: form.permission_codes,
    })
    ElMessage.success('角色已创建')
    router.push(`/admin-roles/${role.id}`)
  } catch {
    // 拦截器已 toast
  } finally {
    submitting.value = false
  }
}
</script>
