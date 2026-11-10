<template>
  <el-alert
    v-if="auth.scopedRolePack"
    type="info"
    :closable="false"
    show-icon
    :title="`当前账号为角色运营，仅显示角色包「${auth.scopedRolePack.name}」的${noun}`"
    style="margin-bottom: 12px"
  />
</template>

<script setup lang="ts">
import { useAuthStore } from '../stores/auth'

// 角色运营（角色包 ↔ 后台账号 1:1 绑定）数据域提示条：后端已按绑定过滤，这里只做说明。
defineProps<{ noun: string }>()
const auth = useAuthStore()
</script>
