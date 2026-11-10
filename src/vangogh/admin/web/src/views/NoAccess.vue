<template>
  <el-empty class="no-access" description="">
    <template #description>
      <p class="no-access__title">你的账号暂时没有可访问的页面</p>
      <p class="no-access__hint">
        后台按权限码显隐菜单。请联系管理员在「系统 → 后台用户」为
        <code>{{ auth.session?.display_name || auth.session?.username || '当前账号' }}</code>
        分配后台角色。
      </p>
    </template>
    <el-button @click="logout">退出登录</el-button>
  </el-empty>
</template>

<script setup lang="ts">
import { useRouter } from 'vue-router'
import { useAuthStore } from '../stores/auth'

const auth = useAuthStore()
const router = useRouter()

function logout() {
  auth.clear()
  void router.replace('/login')
}
</script>

<style scoped>
.no-access {
  padding-top: 12vh;
}
.no-access__title {
  font-size: var(--ht-font-size-lg);
  font-weight: 600;
  color: var(--ht-text-strong);
  margin-bottom: var(--ht-space-2);
}
.no-access__hint {
  color: var(--ht-text-muted);
  font-size: var(--ht-font-size-sm);
  line-height: 1.7;
}
</style>
