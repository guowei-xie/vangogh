import { onBeforeUnmount, onMounted } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { ElMessageBox } from 'element-plus'

export interface DirtyGuardOptions {
  isDirty: () => boolean
  title?: string
  message?: string
  beforeUnloadEnabled?: () => boolean
}

/**
 * 编辑态脏检查：
 * - 路由切换时弹确认（vue-router beforeRouteLeave）
 * - 关闭标签 / 刷新时触发 beforeunload（浏览器原生）
 */
export function useDirtyGuard(opts: DirtyGuardOptions): void {
  const title = opts.title ?? '放弃未保存的修改？'
  const message = opts.message ?? '当前页有未提交的改动，离开后将丢失。是否继续？'

  onBeforeRouteLeave(async () => {
    if (!opts.isDirty()) return true
    try {
      await ElMessageBox.confirm(message, title, {
        confirmButtonText: '放弃改动',
        cancelButtonText: '留在此页',
        type: 'warning',
      })
      return true
    } catch {
      return false
    }
  })

  const beforeUnload = (e: BeforeUnloadEvent) => {
    const enabled = opts.beforeUnloadEnabled ? opts.beforeUnloadEnabled() : opts.isDirty()
    if (!enabled) return
    e.preventDefault()
    e.returnValue = ''
  }

  onMounted(() => window.addEventListener('beforeunload', beforeUnload))
  onBeforeUnmount(() => window.removeEventListener('beforeunload', beforeUnload))
}
