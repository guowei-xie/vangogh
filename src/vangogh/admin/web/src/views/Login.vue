<template>
  <div class="login-wrap night-scene">
    <div class="bkg night-bg-image">
      <ul ref="stageRef" class="stage">
        <li class="layer buildings" data-depth="0.06"></li>
        <li class="layer tree" data-depth="0.15"></li>
      </ul>
    </div>

    <div class="login-title">
      <h1>VAN GOGH</h1>
    </div>

    <div class="ring">
      <i aria-hidden="true"></i>
      <i aria-hidden="true"></i>
      <i aria-hidden="true"></i>

      <form v-if="localEnabled" class="local-form" @submit.prevent="loginWithPassword">
        <el-input
          v-model="form.username"
          class="night-input"
          placeholder="用户名"
          autocomplete="username"
          size="large"
        />
        <el-input
          v-model="form.password"
          class="night-input"
          type="password"
          placeholder="密码"
          autocomplete="current-password"
          size="large"
          show-password
        />
        <p v-if="loginError" class="login-error" role="alert">{{ loginError }}</p>
        <el-button
          class="submit-btn"
          native-type="submit"
          :loading="submitting"
          :disabled="!form.username || !form.password"
        >
          Sign in
        </el-button>
        <el-button v-if="larkEnabled" class="lark-link" link @click="loginWithLark">
          使用飞书登录
        </el-button>
      </form>

      <el-button
        v-else-if="larkEnabled"
        class="lark-btn"
        @click="loginWithLark"
      >
        Sign in
      </el-button>

      <el-alert
        v-else-if="statusLoaded"
        class="lark-alert"
        type="warning"
        :closable="false"
        show-icon
        title="未启用任何登录方式"
        description="请在配置 [auth] providers 中开启 local（本地账号）或 lark（飞书）。"
      />
    </div>
  </div>
</template>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { isAxiosError } from 'axios'
import Parallax from 'parallax-js'
import { authApi } from '../api/auth'
import { humanizeAxiosError } from '../api/errorMessages'
import { useAuthStore } from '../stores/auth'
import { appBasePath } from '../utils/appBase'
import '../styles/login-night.css'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const localEnabled = ref(false)
const larkEnabled = ref(false)
const statusLoaded = ref(false)
const submitting = ref(false)
const loginError = ref('')
const form = reactive({ username: '', password: '' })
const stageRef = ref<HTMLElement | null>(null)
let parallaxInstance: Parallax | null = null

function redirectTarget(): string {
  return (route.query.redirect as string) || '/'
}

onMounted(async () => {
  // 先把网络请求发出去，再做视差初始化的同步 DOM 工作（构造时有布局读写）。
  const statusPromise = authApi.status()
  if (stageRef.value && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    parallaxInstance = new Parallax(stageRef.value)
  }
  try {
    const { providers } = await statusPromise
    localEnabled.value = providers.includes('local')
    larkEnabled.value = providers.includes('lark')
  } catch {
    localEnabled.value = false
    larkEnabled.value = false
  } finally {
    statusLoaded.value = true
  }
})

onBeforeUnmount(() => {
  parallaxInstance?.destroy()
  parallaxInstance = null
})

async function loginWithPassword() {
  if (!form.username || !form.password || submitting.value) return
  submitting.value = true
  loginError.value = ''
  try {
    const resp = await authApi.localLogin(form.username.trim(), form.password)
    auth.setToken(resp.token, resp.expires_at)
    await auth.loadSession()
    ElMessage.success('登录成功')
    void router.replace(redirectTarget())
  } catch (e) {
    form.password = ''
    if (isAxiosError(e) && e.response?.status === 401) {
      loginError.value = '用户名或密码错误'
    } else {
      auth.clear()
      loginError.value = humanizeAxiosError(e, '登录失败，请稍后再试')
    }
  } finally {
    submitting.value = false
  }
}

function loginWithLark() {
  // 整页跳转到后端 login 端点；SPA 路由是 /dashboard 这类，需带应用 base 前缀作为回跳目标。
  const dest = appBasePath() + redirectTarget()
  window.location.href = authApi.larkLoginUrl(dest)
}
</script>

<style scoped>
.login-wrap {
  position: relative;
  width: 100%;
  height: 100vh;
  overflow: hidden;
}

/* ---------- 夜景分层 ---------- */

.bkg {
  position: absolute;
  inset: 0;
}

.stage {
  position: relative;
  margin: 0;
  padding: 0;
  list-style: none;
  width: 100%;
  height: 100%;
}

/* 兜底定位：parallax-js 初始化后会用内联样式接管 position/left/top；
   reduced-motion 下跳过初始化，靠这里保证层叠仍然成立。 */
.layer {
  position: absolute;
  top: 0;
  left: 0;
  background-repeat: no-repeat;
  background-size: cover;
}

.buildings {
  background-image: url('../assets/login/building.png');
  background-position: 0 0;
  width: 105%;
  height: 100vh;
  margin-top: -1%;
  margin-left: -4%;
}

.tree {
  background-image: url('../assets/login/tree.png');
  background-position: 0 0;
  width: 100%;
  height: 100%;
  margin-top: 2%;
}

@media (max-width: 768px) {
  .bkg {
    background-position: 80% 0;
  }
  .buildings {
    width: 114%;
    margin-left: -12%;
  }
  .tree {
    margin-left: -10%;
  }
}

@media (min-width: 1150px) {
  .buildings {
    background-position: 0 center;
    margin-top: 0;
  }
}

/* ---------- 标题 ---------- */

.login-title {
  position: absolute;
  left: 0;
  right: 0;
  top: 24%;
  margin-inline: auto;
  width: min(90%, 720px);
  text-align: center;
  color: var(--night-white);
  text-transform: uppercase;
  pointer-events: none;
  --rise-from: 150%;
  animation: riseIn 2.2s ease-in-out;
}

.login-title h1 {
  margin: 0;
  font-family: Georgia, 'Times New Roman', 'Songti SC', serif;
  font-size: clamp(1.8em, 4.5vw, 3.4em);
  font-weight: 700;
  letter-spacing: 0.12em;
  text-shadow: 0 2px 18px rgba(10, 20, 60, 0.6);
}

/* ---------- 旋转光环（参照 codepen Gogh/gOqVqBx，配色改夜景系） ---------- */

.ring {
  position: absolute;
  left: 0;
  right: 0;
  top: 56%;
  translate: 0 -50%;
  margin-inline: auto;
  width: min(400px, 84vw);
  aspect-ratio: 1;
  display: grid;
  place-items: center;
  --rise-from: 24px;
  animation: riseIn 1s ease-out 0.6s both;
}

.ring i {
  position: absolute;
  inset: 0;
  border: 2px solid var(--night-white);
  border-radius: 41% 44% 56% 59% / 38% 62% 63% 37%;
  transition: border 0.5s, filter 0.5s;
}

.ring i:nth-child(1) {
  --clr: var(--night-accent); /* 琥珀橙 */
  border-radius: 38% 62% 63% 37% / 41% 44% 56% 59%;
  animation: ringSpin 6s linear infinite;
}

.ring i:nth-child(2) {
  --clr: var(--night-star);
  animation: ringSpin 4s linear infinite;
}

.ring i:nth-child(3) {
  --clr: var(--night-moon);
  animation: ringSpin 10s linear infinite reverse;
}

.ring:hover i {
  border: 6px solid var(--clr);
  filter: drop-shadow(0 0 20px var(--clr));
}

/* ---------- 圆形登录按钮（琥珀橙描边 + 辉光动效） ---------- */

.ring .lark-btn {
  --el-button-bg-color: transparent;
  --el-button-text-color: var(--night-accent);
  --el-button-border-color: var(--night-accent);
  --el-button-hover-bg-color: var(--night-accent);
  --el-button-hover-text-color: var(--night-bg);
  --el-button-hover-border-color: var(--night-accent);
  --el-button-active-bg-color: var(--night-accent);
  --el-button-active-text-color: var(--night-bg);
  --el-button-active-border-color: var(--night-accent);

  position: relative;
  width: 148px;
  height: 148px;
  border-radius: 50%;
  border-width: 2px;
  font-size: var(--ht-font-size-lg);
  text-transform: uppercase;
  letter-spacing: 0.14em;
  font-weight: 600;
  transition: transform 0.3s ease;
}

/* 辉光放在伪元素上、只动 opacity —— 纯合成层动画，
   避免直接对 box-shadow 做关键帧导致登录页常驻逐帧重绘。 */
.ring .lark-btn::after {
  content: '';
  position: absolute;
  inset: -2px;
  border-radius: inherit;
  box-shadow: 0 0 16px rgba(var(--night-accent-rgb), 0.55);
  opacity: 0.25;
  animation: glowPulse 3s ease-in-out infinite;
  pointer-events: none;
}

.ring .lark-btn:hover,
.ring .lark-btn:focus-visible {
  transform: scale(1.05);
}

.ring .lark-btn:hover::after,
.ring .lark-btn:focus-visible::after {
  opacity: 1;
  animation: none;
}

.ring .lark-btn:active {
  transform: scale(1);
}

/* ---------- 本地账号表单（光环内居中） ---------- */

.local-form {
  position: relative;
  z-index: 1;
  width: min(240px, 62%);
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 12px;
}

.local-form .night-input :deep(.el-input__wrapper) {
  background: rgba(10, 20, 60, 0.45);
  box-shadow: 0 0 0 1px rgba(255, 255, 255, 0.35) inset;
}

.local-form .night-input :deep(.el-input__wrapper.is-focus) {
  box-shadow: 0 0 0 1px var(--night-accent) inset;
}

.local-form .night-input :deep(.el-input__inner) {
  color: var(--night-white);
}

.local-form .night-input :deep(.el-input__inner::placeholder) {
  color: rgba(255, 255, 255, 0.6);
}

.local-form .submit-btn {
  --el-button-bg-color: transparent;
  --el-button-text-color: var(--night-accent);
  --el-button-border-color: var(--night-accent);
  --el-button-hover-bg-color: var(--night-accent);
  --el-button-hover-text-color: var(--night-bg);
  --el-button-hover-border-color: var(--night-accent);
  --el-button-active-bg-color: var(--night-accent);
  --el-button-active-text-color: var(--night-bg);
  --el-button-active-border-color: var(--night-accent);
  --el-button-disabled-bg-color: transparent;
  --el-button-disabled-text-color: rgba(255, 255, 255, 0.45);
  --el-button-disabled-border-color: rgba(255, 255, 255, 0.3);

  height: 40px;
  border-width: 2px;
  border-radius: 20px;
  text-transform: uppercase;
  letter-spacing: 0.14em;
  font-weight: 600;
}

.local-form .lark-link {
  margin: 0;
  align-self: center;
  color: var(--night-white);
}

.local-form .lark-link:hover {
  color: var(--night-accent);
}

.login-error {
  margin: -4px 0 0;
  font-size: var(--ht-font-size-sm, 12px);
  color: #ffb4a8;
  text-align: center;
}

/* ---------- 降级提示（暗色适配） ---------- */

.ring .lark-alert {
  width: min(300px, 76%);
  background: rgba(var(--night-accent-rgb), 0.12);
  border: 1px solid rgba(var(--night-accent-rgb), 0.35);
  text-align: left;
}

.ring .lark-alert :deep(.el-alert__title) {
  color: var(--night-accent);
}

.ring .lark-alert :deep(.el-alert__description) {
  color: var(--night-white);
}

/* ---------- 动画 ---------- */

@keyframes riseIn {
  0% {
    transform: translateY(var(--rise-from));
    opacity: 0;
  }
  100% {
    transform: translateY(0);
    opacity: 1;
  }
}

@keyframes glowPulse {
  0%,
  100% {
    opacity: 0.25;
  }
  50% {
    opacity: 1;
  }
}

@keyframes ringSpin {
  to {
    transform: rotate(360deg);
  }
}

@media (prefers-reduced-motion: reduce) {
  .login-title,
  .ring,
  .ring i,
  .ring .lark-btn::after {
    animation: none;
  }
}
</style>
