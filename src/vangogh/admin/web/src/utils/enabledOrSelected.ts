/**
 * 选择器选项口径：只列启用项；已选中的停用项也留着（否则 tag 只剩裸 code，
 * 停用引用悄悄留在配置里），由调用方打「已停用」标记，好让人看见并移除。
 */
export function enabledOrSelected<T extends { code: string; enabled: boolean }>(
  items: readonly T[],
  selectedCodes: readonly string[],
): T[] {
  const selected = new Set(selectedCodes)
  return items.filter((o) => o.enabled || selected.has(o.code))
}
