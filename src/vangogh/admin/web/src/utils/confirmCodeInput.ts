import { ElMessageBox } from 'element-plus'

export interface ConfirmCodeInputOptions {
  /** 弹窗标题，建议「删除角色包」等动名词组合 */
  title: string
  /** 主体描述，回答"将发生什么"。可多行。 */
  content?: string | string[]
  /** 用户必须输入这个字符串才能放行（通常是目标实体的 code） */
  expected: string
  confirmText?: string
  cancelText?: string
  /** 输入框 placeholder，默认提示输入 expected */
  placeholder?: string
  /** 校验失败时的错误提示 */
  errorMessage?: string
}

/** Hard confirm: user must type `expected` verbatim to proceed. Returns false on cancel. */
export async function confirmCodeInput(opts: ConfirmCodeInputOptions): Promise<boolean> {
  const lines = opts.content == null ? [] : [opts.content].flat()
  const message = [
    ...lines,
    `请输入完整 code "${opts.expected}" 以确认：`,
  ].join('\n')

  try {
    await ElMessageBox.prompt(message, opts.title, {
      confirmButtonText: opts.confirmText ?? '确认删除',
      cancelButtonText: opts.cancelText ?? '取消',
      confirmButtonClass: 'el-button--danger',
      type: 'warning',
      inputPlaceholder: opts.placeholder ?? opts.expected,
      inputValidator: (v) => (v ?? '').trim() === opts.expected,
      inputErrorMessage: opts.errorMessage ?? '输入不匹配，请完整复制 code',
    })
    return true
  } catch {
    return false
  }
}
