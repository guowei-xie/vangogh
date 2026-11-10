import { onBeforeUnmount, onMounted } from 'vue'

/**
 * 全局键盘快捷键。
 *
 * keys 形如 ['cmd+k', 'ctrl+k']，多个 alias 任一命中即触发。
 * - 在 input/textarea/contenteditable 中默认不触发，除非传 allowInInput=true。
 * - 修饰键支持 cmd/meta、ctrl、alt、shift。
 */
export interface ShortcutOptions {
  allowInInput?: boolean
}

interface ParsedKey {
  meta: boolean
  ctrl: boolean
  alt: boolean
  shift: boolean
  key: string
}

function parse(combo: string): ParsedKey {
  const parts = combo.toLowerCase().split('+').map((s) => s.trim())
  return {
    meta: parts.includes('cmd') || parts.includes('meta'),
    ctrl: parts.includes('ctrl'),
    alt: parts.includes('alt') || parts.includes('option'),
    shift: parts.includes('shift'),
    key: parts[parts.length - 1],
  }
}

function isEditableTarget(e: KeyboardEvent): boolean {
  const t = e.target as HTMLElement | null
  if (!t) return false
  if (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT') return true
  if (t.isContentEditable) return true
  return false
}

export function useShortcut(
  keys: string | string[],
  handler: (e: KeyboardEvent) => void,
  opts: ShortcutOptions = {},
) {
  const list = (Array.isArray(keys) ? keys : [keys]).map(parse)

  function onKeyDown(e: KeyboardEvent) {
    if (!opts.allowInInput && isEditableTarget(e)) return
    const ek = e.key.toLowerCase()
    for (const p of list) {
      if (
        p.meta === e.metaKey &&
        p.ctrl === e.ctrlKey &&
        p.alt === e.altKey &&
        p.shift === e.shiftKey &&
        p.key === ek
      ) {
        e.preventDefault()
        handler(e)
        return
      }
    }
  }

  onMounted(() => window.addEventListener('keydown', onKeyDown))
  onBeforeUnmount(() => window.removeEventListener('keydown', onKeyDown))
}
