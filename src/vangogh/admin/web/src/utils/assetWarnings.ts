import { h } from 'vue'
import { ElNotification } from 'element-plus'
import type { AssetWarning } from '../api/content'

/** 资产保存 / 提案提交合并时，工作流 contract 引用有问题 */
export const REF_WARNINGS_TITLE = '已保存，但依赖声明有问题'
export const REF_MERGE_WARNINGS_TITLE = '已合并，但依赖声明有问题'
export const REF_SUBMIT_WARNINGS_TITLE = '已提交，但依赖声明有问题'
/** compose / 覆盖保存 / 合并角色包版本提案时，包内一致性告警 */
export const COMPOSE_WARNINGS_TITLE = '工作流依赖的方法 / 指标未编入本版本'

/** 保存 / compose 的弱校验告警：成功照常，额外弹一条不自动消失的提醒，列出每条问题。 */
export function notifyWarnings(warnings: AssetWarning[] | undefined, title: string): void {
  if (!warnings?.length) return
  ElNotification({
    type: 'warning',
    title,
    duration: 0,
    message: h(
      'ul',
      { style: 'margin: 0; padding-left: 18px' },
      warnings.map((w) => h('li', w.message)),
    ),
  })
}
