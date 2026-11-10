import { ElMessage, ElMessageBox } from 'element-plus'
import { h } from 'vue'
import { tablesApi } from '../api/tables'
import { extractBackendError, humanizeAxiosError } from '../api/errorMessages'
import { isAuthExpired } from '../api/client'
import { confirmDanger } from './confirmDanger'

interface RoleRef {
  role_pack_code: string
  role_pack_name: string
  version: string
}
interface AppRef {
  code: string
  name: string
}

/**
 * 表下线：二次确认 → 调接口；仍被引用（409 TABLE_IN_USE）时列出引用方，让人先去解除。
 * 表元数据列表 / 详情 / 数据源「远端已删除」三处共用。返回是否已下线。
 */
export async function disableTableWithConfirm(name: string): Promise<boolean> {
  const ok = await confirmDanger({
    title: `下线表 ${name}？`,
    content: [
      '下线后：后台列表与资产全景默认不展示；模型侧看不到这张表，查询会直接报「已下线」。',
      '仍被生效角色包或数据应用引用的表不能下线，需先移除引用。',
    ],
    hint: '可在「表元数据 → 归档」中恢复。',
    confirmText: '下线',
  })
  if (!ok) return false
  try {
    await tablesApi.disable(name)
    ElMessage.success('已下线')
    return true
  } catch (e) {
    if (isAuthExpired(e)) return false
    const err = extractBackendError(e)
    if (err.code === 'TABLE_IN_USE') {
      const roles = (err.details?.role_packs as RoleRef[] | undefined) ?? []
      const apps = (err.details?.data_apps as AppRef[] | undefined) ?? []
      const lines = [
        ...roles.map((r) => `角色包：${r.role_pack_name}（${r.role_pack_code}）@${r.version}`),
        ...apps.map((a) => `数据应用：${a.name}（${a.code}）`),
      ]
      await ElMessageBox.alert(
        h('div', [
          h('p', { style: 'margin: 0 0 8px' }, '这张表仍被以下对象引用，请先移除引用再下线：'),
          ...lines.map((l) => h('p', { style: 'margin: 2px 0' }, l)),
        ]),
        '无法下线',
        { type: 'warning', confirmButtonText: '知道了' },
      ).catch(() => undefined)
    } else {
      ElMessage.error(humanizeAxiosError(e, '下线失败'))
    }
    return false
  }
}

export async function enableTable(name: string): Promise<boolean> {
  try {
    await tablesApi.enable(name)
    ElMessage.success('已恢复')
    return true
  } catch {
    return false // 拦截器已 toast
  }
}
