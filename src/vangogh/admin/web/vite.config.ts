import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  // 默认与 [admin] public_prefix = /vangogh 搭配；换前缀时构建前设置 VANGOGH_WEB_BASE（如 /foo/admin/）
  base: process.env.VANGOGH_WEB_BASE || '/vangogh/admin/',
  build: {
    outDir: 'dist',
    emptyOutDir: true,
  },
  server: {
    port: 5173,
    proxy: {
      '/admin/api': {
        target: 'http://127.0.0.1:8090',
        changeOrigin: false,
      },
      '/vangogh/admin/api': {
        target: 'http://127.0.0.1:8090',
        changeOrigin: false,
      },
    },
  },
})
