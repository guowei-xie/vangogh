/** 把文本解析成 JSON 对象（空文本当 {}）；不是合法 JSON 或不是对象时抛 Error，message 可直接展示。 */
export function parseJsonObject(text: unknown): Record<string, unknown> {
  const parsed = JSON.parse(String(text ?? '{}') || '{}')
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error('必须是 JSON 对象')
  }
  return parsed as Record<string, unknown>
}
