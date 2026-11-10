import { ElMessage } from 'element-plus'

/** 解析 sql_template / method 的 params_schema JSON 文本；失败时弹消息并返回 null。 */
export function parseParamsSchema(text: unknown): Record<string, unknown>[] | null {
  try {
    return JSON.parse(String(text ?? '[]') || '[]')
  } catch (e) {
    ElMessage.error(`params_schema 解析失败：${(e as Error).message}`)
    return null
  }
}
