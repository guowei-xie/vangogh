import { ElMessage, ElMessageBox } from 'element-plus'
import type { Ref } from 'vue'
import type { AxiosError } from 'axios'

type AssetKind = 'metric' | 'method' | 'sql_template' | 'workflow' | 'system_prompt'

const KIND_LABEL: Record<AssetKind, string> = {
  metric: '指标',
  method: '方法论',
  sql_template: 'SQL 模板',
  workflow: '工作流',
  system_prompt: '系统提示词',
}

export interface AssetSelections {
  metric: Ref<string[]>
  method: Ref<string[]>
  sql_template: Ref<string[]>
  workflow?: Ref<string[]>
  system_prompt?: Ref<string[]>
}

/**
 * 提交 compose_version 后捕获 ASSET_NOT_FOUND，弹窗列出缺失项并支持一键从对应
 * selection 中剔除，避免用户手动逐一定位归档资产。
 *
 * 用法：catch(e => handleAssetConflict(e, { metric: refA, method: refB, sql_template: refC }))
 */
export async function handleAssetConflict(
  err: AxiosError,
  selections: AssetSelections,
): Promise<void> {
  const payload = err.response?.data as
    | { error?: { code?: string; details?: Record<string, unknown> } }
    | undefined
  if (payload?.error?.code !== 'ASSET_NOT_FOUND') return

  const details = payload.error.details ?? {}
  const missing = Array.isArray(details.missing_codes) ? (details.missing_codes as string[]) : []
  const kind = String(details.asset_type ?? '') as AssetKind
  const label = KIND_LABEL[kind] ?? kind
  if (!missing.length) return

  try {
    await ElMessageBox.confirm(
      `以下 ${label} 当前不在「已生效」状态：${missing.join(', ')}。\n是否从本次版本中移除这些项并继续？`,
      `${label} 已归档或未发布`,
      { confirmButtonText: '移除并继续', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }

  const target = selections[kind]
  if (!target) return
  target.value = target.value.filter((c: string) => !missing.includes(c))
  ElMessage.info(`已移除 ${missing.length} 项，请重新提交`)
}
