import { ElMessageBox } from 'element-plus'
import { h } from 'vue'

export interface ConfirmDangerOptions {
  /** 弹窗标题，建议格式：「确认 [操作名]？」 */
  title: string
  /** 主体描述，回答"将发生什么"。可多行 */
  content: string | string[]
  /** 二次确认按钮文案，例如「设为发布中」「立即吊销」 */
  confirmText?: string
  cancelText?: string
  /** danger 红色按钮 / warning 黄色按钮 */
  type?: 'danger' | 'warning'
  /** 额外副作用提示（小字注脚） */
  hint?: string
}

/**
 * 危险操作统一确认入口。所有 release / revoke / archive / pin 全量替换等
 * 不可逆或会影响其他用户的操作都应走这里。
 *
 * 返回 true 表示用户确认，false 表示取消。调用方写 `if (!(await confirmDanger(...))) return`，
 * 避免 try/catch 噪声。
 */
export async function confirmDanger(opts: ConfirmDangerOptions): Promise<boolean> {
  const lines = Array.isArray(opts.content) ? opts.content : [opts.content]
  const isDanger = (opts.type ?? 'danger') === 'danger'

  try {
    await ElMessageBox({
      title: opts.title,
      confirmButtonText: opts.confirmText ?? '确认',
      cancelButtonText: opts.cancelText ?? '取消',
      showCancelButton: true,
      confirmButtonClass: isDanger ? 'el-button--danger' : 'el-button--warning',
      type: isDanger ? 'warning' : 'info',
      message: h('div', { class: 'confirm-danger-body' }, [
        ...lines.map((l) => h('p', { style: 'margin: 4px 0; line-height: 1.6;' }, l)),
        opts.hint
          ? h('p', { style: 'margin-top: 12px; color: #909399; font-size: 12px;' }, opts.hint)
          : null,
      ]),
    })
    return true
  } catch {
    return false
  }
}
