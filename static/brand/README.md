# vangogh 品牌图标套件

由运营后台侧栏的动态品牌标识（`src/vangogh/admin/web/src/components/BrandMark.vue`，三条交错 blob 圆环）定稿而来的静态版本。打开 `preview.html` 可在浅色、深色、深夜蓝三种底色上一次看完全部资产。

## 文件清单

| 文件 | 用途 |
|---|---|
| `mark.svg` | 图形标，透明底，**浅色背景**用 |
| `mark-dark.svg` | 图形标，透明底，**深色背景**用（黄环提亮为星光黄） |
| `mark-favicon.svg` | 加粗描边版，**仅限 ≤32px**（favicon、小图标）；大尺寸会显得笨重 |
| `app-icon.svg` | 深夜蓝圆角方底 + 三环：头像、插件图标、应用图标、群机器人头像 |
| `logo-horizontal.svg` / `logo-horizontal-dark.svg` | 图形标 + 「VAN GOGH」横版字标，浅底 / 深底 |
| `favicon.ico` | 16 / 32 / 48 多尺寸 ICO |
| `png/mark-{16…1024}.png` | 图形标位图（16、32 两档由加粗版导出） |
| `png/mark-dark-{48…1024}.png` | 深底图形标位图 |
| `png/app-icon-{16…1024}.png` | 应用图标位图（180 = apple-touch-icon，192/512 = PWA） |
| `png/logo-horizontal[-dark]@{2,4}x.png` | 横版字标位图（1x 为 560×120） |

尺寸档位：16 / 32 / 48 / 64 / 128 / 180 / 192 / 256 / 512 / 1024。

## 配色

与 `src/vangogh/admin/web/src/styles/tokens.css` 保持一致：

| 角色 | 色值 | token |
|---|---|---|
| 橙环 | `#fda428` | `--ht-mark-1` |
| 黄环（浅底 / 深底） | `#f0c419` / `#ffde59` | `--ht-mark-2` |
| 蓝环 | `#7ea6ff` | `--ht-mark-3` |
| 字标渐变（浅底） | `#6366f1 → #8b5cf6` | `--ht-brand-gradient` |
| 字标渐变（深底） | `#a5b4fc → #c4b5fd` | — |
| 应用图标底色 | `#1f46a8 → #14317f` | 登录页 `--night-bg` |

## 使用规范

- **最小尺寸**：图形标 16px（须用加粗版）；横版字标宽度不小于 120px，再小改用单独图形标。
- **留白**：四周至少留出图形标高度的 1/4。
- 浅底用 `mark` / `logo-horizontal`，深底用 `*-dark`；彩色或照片背景用 `app-icon`。
- 不要拉伸变形、改色或给圆环加描边/阴影。
- 字标在 SVG 里是 `<text>`（系统无衬线字体 + `textLength` 锁宽），不同机器字形略有差异；**对外材料（PPT、印刷、飞书文档）请用 `png/` 下的位图**。

## 重新生成

所有 SVG 都由 `build.py` 计算生成（blob 旋转后要精确收进画布），改造型或配色请改脚本，不要直接手改产物：

```bash
uv run --no-project --with playwright --with pillow python static/brand/build.py
```

脚本会重写本目录全部 SVG / PNG / ICO，并同步 `src/vangogh/admin/web/public/` 下的 `favicon.svg`、`favicon.ico`、`apple-touch-icon.png`；之后需重新构建 admin web（`pnpm build`）。依赖本机 Playwright 的 Chromium（`playwright install chromium`）。

> 与动态 BrandMark 的区别：该 blob 近似三重对称，BrandMark 静态态的 0°/120°/240° 相位会让三环重叠成一圈（动画靠三种转速才分开），静态 logo 改用 0°/40°/80° 错开。
