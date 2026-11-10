/**
 * localStorage 草稿暂存：返回 { load, save, clear }。
 * 浅 JSON 序列化；自动加 schemaVersion 以便日后破坏性升级丢弃旧草稿。
 */
export function useLocalDraft<T>(key: string, schemaVersion = 1) {
  const fullKey = `vangogh-draft:${key}:v${schemaVersion}`
  return {
    load(): T | null {
      try {
        const raw = localStorage.getItem(fullKey)
        return raw ? (JSON.parse(raw) as T) : null
      } catch {
        return null
      }
    },
    save(data: T): void {
      try {
        localStorage.setItem(fullKey, JSON.stringify(data))
      } catch {
        // 容量满或私有模式：静默忽略
      }
    },
    clear(): void {
      localStorage.removeItem(fullKey)
    },
  }
}
