import type { AxiosError } from 'axios'
import { ElMessage, ElMessageBox } from 'element-plus'
import { rolePacksApi } from '../api/rolePacks'
import { confirmCodeInput } from './confirmCodeInput'

interface BackendError {
  code?: string
  details?: Record<string, unknown>
}

export interface ArchiveRolePackOptions {
  title?: string
  content?: string[]
  confirmText?: string
  successMessage?: string
}

/** 归档（软删除）流程：弹窗确认 → 调接口 → 友好化已知前置校验错误。
 *  返回 true 表示归档成功；false 表示用户取消或后端报错。 */
export async function deleteRolePackWithConfirm(
  pack: { code: string; name: string },
  opts: ArchiveRolePackOptions = {},
): Promise<boolean> {
  const ok = await confirmCodeInput({
    title: opts.title ?? '删除角色包',
    content: opts.content ?? [
      `即将把角色包「${pack.name}」(${pack.code}) 软删除：状态置为 archived。`,
      '行数据、历史版本、ACL、反馈、审计均保留，必要时可由 DBA 恢复。',
    ],
    expected: pack.code,
    confirmText: opts.confirmText ?? '确认删除',
  })
  if (!ok) return false

  try {
    await rolePacksApi.delete(pack.code)
    ElMessage.success(opts.successMessage ?? `角色包 ${pack.code} 已归档`)
    return true
  } catch (e) {
    const body = (e as AxiosError<{ error?: BackendError }>).response?.data?.error
    if (body?.code === 'ROLE_PACK_HAS_BOUND_TOKENS') {
      const ids = (body.details?.bound_token_ids as number[] | undefined) ?? []
      const total = (body.details?.bound_token_total as number | undefined) ?? ids.length
      ElMessage.error(
        `仍有 ${total} 个 token 绑定（${ids.slice(0, 5).join(', ')}${total > 5 ? ' …' : ''}），请先解绑`,
      )
    } else if (body?.code === 'ROLE_PACK_HAS_RELEASED_VERSION') {
      const vs = (body.details?.released_versions as string[] | undefined) ?? []
      ElMessage.error(`存在已发布版本：${vs.join(', ')}`)
    }
    // 其他错误码由 axios 拦截器统一 toast
    return false
  }
}

/** 归档恢复流程：confirm → 调接口 → toast。返回 true 表示恢复成功。 */
export async function restoreRolePackWithConfirm(
  pack: { code: string },
): Promise<boolean> {
  const confirmed = await ElMessageBox.confirm(
    `将「${pack.code}」从归档恢复为 draft 状态。版本发布状态不会自动恢复，仍需重新走 release。`,
    '恢复角色包',
    { confirmButtonText: '恢复', cancelButtonText: '取消', type: 'info' },
  ).then(() => true, () => false)
  if (!confirmed) return false
  await rolePacksApi.restore(pack.code)
  ElMessage.success(`角色包 ${pack.code} 已恢复为 draft`)
  return true
}
