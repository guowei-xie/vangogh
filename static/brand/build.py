"""vangogh 品牌图标套件生成脚本。

一条命令重建 static/brand/ 下全部 SVG / PNG / ICO，并同步 admin web 的 favicon：

    uv run --with playwright --with pillow python static/brand/build.py

图形来源：admin 侧栏 BrandMark 组件（src/vangogh/admin/web/src/components/BrandMark.vue）
—— 三条同形 blob 圆环，形状等价于 CSS
``border-radius: 30% 70% 70% 30% / 30% 30% 70% 70%``，按 PHASES 静态相位错开。
注意：该 blob 近似三重对称（圆角三角），BrandMark 的 0°/120°/240° 静态相位会让三环几乎重叠成一圈
（动画版靠三种转速才分得开），静态 logo 改在 0~120° 内均匀错开。
配色取自 admin web 的 styles/tokens.css（--ht-mark-1/2/3、品牌渐变）。

SVG 由本脚本计算生成（旋转后的 blob 要精确收进画布，手写坐标容易出界），
改造型/配色请改这里再重跑，不要直接手改产物。
"""

from __future__ import annotations

import math
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
PNG_DIR = HERE / "png"
ADMIN_PUBLIC = REPO / "src/vangogh/admin/web/public"

# ---- 配色（与 styles/tokens.css 保持一致） ----
ORANGE = "#fda428"  # --ht-mark-1
YELLOW_LIGHT_BG = "#f0c419"  # --ht-mark-2（浅底，压深避免白底看不见）
YELLOW_DARK_BG = "#ffde59"  # --ht-mark-2（深底，登录页星光黄原色）
BLUE = "#7ea6ff"  # --ht-mark-3
NIGHT_BG = "#14317f"  # 登录页 --night-bg
NIGHT_BG_TOP = "#1f46a8"
BRAND_GRAD = ("#6366f1", "#8b5cf6")  # --ht-brand-gradient
BRAND_GRAD_DARK = ("#a5b4fc", "#c4b5fd")  # 深底下提亮

FONT_STACK = (
    "Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', 'PingFang SC', "
    "'Helvetica Neue', Helvetica, Arial, sans-serif"
)

# ---- blob 几何：单位盒 0..100，四段椭圆弧的圆心都落在 (30,30) ----
# (rx, ry, 起始角, 终止角)，角度为 SVG 坐标系（y 向下）
_ARCS = [(70, 30, -90, 0), (70, 70, 0, 90), (30, 70, 90, 180), (30, 30, 180, 270)]
_C = (30.0, 30.0)
# 形状几何中心（包围盒中心），旋转围绕它
_O = (50.0, 50.0)


def _blob_max_radius() -> float:
    best = 0.0
    for rx, ry, a0, a1 in _ARCS:
        for i in range(721):
            t = math.radians(a0 + (a1 - a0) * i / 720)
            x = _C[0] + rx * math.cos(t)
            y = _C[1] + ry * math.sin(t)
            best = max(best, math.hypot(x - _O[0], y - _O[1]))
    return best


R_MAX = _blob_max_radius()


def _xf(x: float, y: float, cx: float, cy: float, s: float, deg: float) -> tuple[float, float]:
    """单位盒坐标 → 画布坐标：绕形心旋转 deg、缩放 s、平移到 (cx, cy)。"""
    dx, dy = (x - _O[0]) * s, (y - _O[1]) * s
    r = math.radians(deg)
    return cx + dx * math.cos(r) - dy * math.sin(r), cy + dx * math.sin(r) + dy * math.cos(r)


def blob_path(cx: float, cy: float, radius: float, deg: float) -> str:
    """radius = 旋转后外接圆半径（不含描边）。等比缩放 + 旋转不改变弧的扫向，只需转端点与 x 轴旋转角。"""
    s = radius / R_MAX
    pts = [(30, 0), (100, 30), (30, 100), (0, 30), (30, 0)]
    f = lambda v: f"{v:.2f}".rstrip("0").rstrip(".")  # noqa: E731
    x0, y0 = _xf(*pts[0], cx, cy, s, deg)
    d = [f"M{f(x0)} {f(y0)}"]
    for (rx, ry, _, _), p in zip(_ARCS, pts[1:], strict=True):
        x, y = _xf(*p, cx, cy, s, deg)
        d.append(f"A{f(rx * s)} {f(ry * s)} {f(deg % 360)} 0 1 {f(x)} {f(y)}")
    return " ".join(d) + "Z"


PHASES = (0, 40, 80)


def rings(cx: float, cy: float, radius: float, stroke: float, colors: tuple[str, str, str]) -> str:
    out = []
    for deg, color in zip(PHASES, colors, strict=True):
        out.append(
            f'<path d="{blob_path(cx, cy, radius, deg)}" fill="none" stroke="{color}" '
            f'stroke-width="{stroke:g}" stroke-linejoin="round"/>'
        )
    return "\n  ".join(out)


def svg(w: float, h: float, body: str, title: str) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:g} {h:g}" '
        f'width="{w:g}" height="{h:g}" role="img" aria-label="{title}">\n'
        f"  <title>{title}</title>\n  {body}\n</svg>\n"
    )


# ---- 各资产 ----
STROKE_MAIN = 5.5  # 100 画布；大尺寸下三环交错要看得清，比 BrandMark 2px/26px 略细
STROKE_FAVICON = 11  # 16/32px 专用：加粗保证不发虚
PAD = 1.5


def mark(yellow: str, stroke: float = STROKE_MAIN) -> str:
    r = 50 - PAD - stroke / 2
    return rings(50, 50, r, stroke, (ORANGE, yellow, BLUE))


def app_icon() -> str:
    defs = (
        '<defs><linearGradient id="bg" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0" stop-color="{NIGHT_BG_TOP}"/><stop offset="1" stop-color="{NIGHT_BG}"/>'
        "</linearGradient></defs>"
    )
    tile = '<rect width="100" height="100" rx="22" fill="url(#bg)"/>'
    stroke = 4.5
    body = rings(50, 50, 31 - stroke / 2, stroke, (ORANGE, YELLOW_DARK_BG, BLUE))
    return f"{defs}\n  {tile}\n  {body}"


WORDMARK_W, WORDMARK_H = 560, 120


def horizontal(dark: bool) -> str:
    g0, g1 = BRAND_GRAD_DARK if dark else BRAND_GRAD
    yellow = YELLOW_DARK_BG if dark else YELLOW_LIGHT_BG
    defs = (
        '<defs><linearGradient id="wm" x1="0" y1="0" x2="1" y2="1">'
        f'<stop offset="0" stop-color="{g0}"/><stop offset="1" stop-color="{g1}"/>'
        "</linearGradient></defs>"
    )
    stroke = 6.5
    mark_body = rings(60, 60, 50 - stroke / 2, stroke, (ORANGE, yellow, BLUE))
    # textLength 锁死字宽：不同机器回退字体不同，也保证不溢出画布
    text = (
        f'<text x="140" y="81" font-family="{FONT_STACK}" font-size="58" font-weight="800" '
        f'textLength="412" lengthAdjust="spacingAndGlyphs" fill="url(#wm)">VAN GOGH</text>'
    )
    return f"{defs}\n  {mark_body}\n  {text}"


SVGS: dict[str, tuple[float, float, str, str]] = {
    "mark.svg": (100, 100, mark(YELLOW_LIGHT_BG), "vangogh"),
    "mark-dark.svg": (100, 100, mark(YELLOW_DARK_BG), "vangogh"),
    "mark-favicon.svg": (100, 100, mark(YELLOW_LIGHT_BG, STROKE_FAVICON), "vangogh"),
    "app-icon.svg": (100, 100, app_icon(), "vangogh"),
    "logo-horizontal.svg": (WORDMARK_W, WORDMARK_H, horizontal(False), "VAN GOGH"),
    "logo-horizontal-dark.svg": (WORDMARK_W, WORDMARK_H, horizontal(True), "VAN GOGH"),
}

ICON_SIZES = [16, 32, 48, 64, 128, 180, 192, 256, 512, 1024]
# (源 svg, 输出名模板, 尺寸列表)；≤32px 的 mark 改用加粗的 favicon 版
SQUARE_EXPORTS = [
    ("mark.svg", "mark-{n}.png", [n for n in ICON_SIZES if n > 32]),
    ("mark-favicon.svg", "mark-{n}.png", [16, 32]),
    ("mark-dark.svg", "mark-dark-{n}.png", [n for n in ICON_SIZES if n > 32]),
    ("app-icon.svg", "app-icon-{n}.png", ICON_SIZES),
]
WORDMARK_SCALES = [2, 4]


def write_svgs() -> None:
    for name, (w, h, body, title) in SVGS.items():
        (HERE / name).write_text(svg(w, h, body, title), encoding="utf-8")


def export_pngs() -> None:
    from playwright.sync_api import sync_playwright

    PNG_DIR.mkdir(exist_ok=True)
    html = "<html><body style='margin:0;background:transparent'>{}</body></html>"
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for src, tpl, sizes in SQUARE_EXPORTS:
            data = (HERE / src).read_text(encoding="utf-8")
            for n in sizes:
                page = browser.new_page(viewport={"width": n, "height": n})
                sized = data.replace('width="100" height="100"', f'width="{n}" height="{n}"', 1)
                page.set_content(html.format(sized))
                page.locator("svg").screenshot(
                    path=str(PNG_DIR / tpl.format(n=n)), omit_background=True
                )
                page.close()
        for name in ("logo-horizontal.svg", "logo-horizontal-dark.svg"):
            data = (HERE / name).read_text(encoding="utf-8")
            for k in WORDMARK_SCALES:
                page = browser.new_page(
                    viewport={"width": WORDMARK_W, "height": WORDMARK_H}, device_scale_factor=k
                )
                page.set_content(html.format(data))
                out = PNG_DIR / name.replace(".svg", f"@{k}x.png")
                page.locator("svg").screenshot(path=str(out), omit_background=True)
                page.close()
        browser.close()


def export_ico() -> None:
    from PIL import Image

    imgs = [Image.open(PNG_DIR / f"mark-{n}.png").convert("RGBA") for n in (48, 32, 16)]
    imgs[0].save(
        HERE / "favicon.ico",
        format="ICO",
        sizes=[(48, 48), (32, 32), (16, 16)],
        append_images=imgs[1:],
    )


def sync_admin_public() -> None:
    ADMIN_PUBLIC.mkdir(exist_ok=True)
    shutil.copyfile(HERE / "mark-favicon.svg", ADMIN_PUBLIC / "favicon.svg")
    shutil.copyfile(HERE / "favicon.ico", ADMIN_PUBLIC / "favicon.ico")
    shutil.copyfile(PNG_DIR / "app-icon-180.png", ADMIN_PUBLIC / "apple-touch-icon.png")


def main() -> None:
    write_svgs()
    export_pngs()
    export_ico()
    sync_admin_public()
    print(f"done: {HERE.relative_to(REPO)} + {ADMIN_PUBLIC.relative_to(REPO)}")


if __name__ == "__main__":
    main()
