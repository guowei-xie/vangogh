/**
 * Monaco Web Worker 初始化。
 *
 * 现代 Vite 5 直接用 `?worker` 后缀让 vite 处理 worker 打包，
 * 不再需要 vite-plugin-monaco-editor（它对新版 Vite 兼容性差）。
 *
 * - 仅注册 json / yaml-未启用 / 通用 editor worker；
 *   sql / markdown / python 走 Monaco 自带的 Monarch 语法，不需要独立 worker。
 * - 模块第一次被 import 时执行一次（在 CodeEditor/CodeBlock setup 内调用 ensure 即可）。
 */

import editorWorker from 'monaco-editor/esm/vs/editor/editor.worker?worker'
import jsonWorker from 'monaco-editor/esm/vs/language/json/json.worker?worker'

let initialized = false

export function ensureMonacoEnv() {
  if (initialized) return
  initialized = true

  ;(self as unknown as { MonacoEnvironment: unknown }).MonacoEnvironment = {
    getWorker(_: unknown, label: string) {
      if (label === 'json') return new jsonWorker()
      return new editorWorker()
    },
  }
}
