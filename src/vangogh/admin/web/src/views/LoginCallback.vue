<template>
  <div class="cb-wrap night-scene night-bg-image">
    <div class="cb-card night-glass-card">
      <p v-if="!error" class="cb-loading">正在登录…</p>
      <template v-else>
        <el-result icon="error" title="登录失败" :sub-title="error">
          <template #extra>
            <el-button type="primary" @click="backToLogin">返回登录</el-button>
          </template>
        </el-result>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '../stores/auth'
import '../styles/login-night.css'

const router = useRouter()
const auth = useAuthStore()
const error = ref('')

function parseFragment(): Record<string, string> {
  // 后端回调把令牌放在 URL fragment：#token=...&expires_at=...&redirect=...
  const params = new URLSearchParams(window.location.hash.replace(/^#/, ''))
  const out: Record<string, string> = {}
  params.forEach((v, k) => {
    out[k] = v
  })
  return out
}

function backToLogin() {
  void router.replace('/login')
}

onMounted(async () => {
  const frag = parseFragment()
  const token = frag.token
  if (!token) {
    error.value = '未获取到登录令牌，请重试。'
    return
  }
  auth.setToken(token, frag.expires_at || null)
  try {
    await auth.loadSession()
    // 清掉地址栏 fragment 里的令牌，避免残留在历史记录。
    const dest = (frag.redirect || '/').replace(/^.*?\/admin(?=\/|$)/, '') || '/'
    ElMessage.success('登录成功')
    void router.replace(dest)
  } catch {
    auth.clear()
    error.value = '会话校验失败，请重新登录。'
  }
})
</script>

<style scoped>
.cb-wrap {
  height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
}
.cb-card {
  min-width: 320px;
  text-align: center;
  padding: 24px 32px;
}
.cb-loading {
  margin: 8px 0;
  color: var(--night-white-strong);
  letter-spacing: 0.04em;
}
.cb-card :deep(.el-result__title p) {
  color: var(--night-white-strong);
}
.cb-card :deep(.el-result__subtitle p) {
  color: var(--night-white);
}
</style>
