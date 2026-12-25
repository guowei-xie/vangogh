"""管理后台 FastAPI 入口。所有路由挂在 /admin/api/v1 下，前端 SPA 挂在 /admin。

路由层不再统一加 require_admin：每个 routes/*.py 内部用 require_perm(...) 自己声明权限码，
所以 server.py 这里只负责挂载和异常处理。鉴权细节见 vangogh.admin.auth。
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from vangogh.admin.routes import (
    admin_roles,
    admin_users,
    analytics,
    asset_graph,
    audit,
    auth_lark,
    auth_local,
    change_proposals,
    content,
    data_apps,
    feedback,
    feedback_materials,
    introspect,
    permissions,
    plugin_builds,
    role_packs,
    system_agents,
    system_prompts,
    tables,
    tokens,
    user_preferences,
    workflows,
)
from vangogh.admin.routes import (
    session as session_route,
)
from vangogh.admin.services import remote_source_svc
from vangogh.common import bg_tasks, business_store
from vangogh.common.config import get_config
from vangogh.common.errors import VangoghError
from vangogh.common.logging import setup_logging


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    cfg = get_config()
    setup_logging(cfg.logging.level)
    # 远程数据源已登记表的结构周期重同步（admin 单进程，只在这里起，gateway 不跑）
    for code, src in cfg.data_sources.items():
        if src.enabled and src.auto_sync_interval_min > 0:
            bg_tasks.spawn(
                remote_source_svc.run_auto_sync_loop(code, src.auto_sync_interval_min)
            )
    yield
    await business_store.close_pools()


app = FastAPI(title="vangogh Admin", version="0.1.0", lifespan=_lifespan)


class _PublicPrefixStripMiddleware:
    """剥掉对外子路径前缀再进路由，使 <prefix>/admin/* 与 /admin/* 等价服务。

    对外经反代以子路径（[admin] public_prefix，如 /vangogh）透传进来时，
    路径带前缀；内网直连/健康检查不带。两种入口共用同一套路由。
    """

    def __init__(self, app, prefix: str):
        self.app = app
        self.prefix = prefix.rstrip("/")

    async def __call__(self, scope, receive, send):
        if self.prefix and scope["type"] == "http":
            path = scope.get("path", "")
            if path == self.prefix or path.startswith(self.prefix + "/"):
                scope = dict(scope)
                scope["path"] = path[len(self.prefix):] or "/"
                scope["raw_path"] = scope["path"].encode()
        await self.app(scope, receive, send)


_public_prefix = get_config().admin.public_prefix.strip()
if _public_prefix:
    app.add_middleware(_PublicPrefixStripMiddleware, prefix=_public_prefix)


@app.get("/healthz")
@app.get("/admin/healthz", include_in_schema=False)  # 反代子路径下的健康检查别名
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.exception_handler(VangoghError)
async def _vangogh_handler(_req: Request, exc: VangoghError):
    return JSONResponse({"error": exc.to_dict()}, status_code=exc.http_status)


@app.exception_handler(RequestValidationError)
async def _validation_handler(_req: Request, exc: RequestValidationError):
    """统一 422 响应结构为 {error:{code, message, details}}，与 VangoghError 对齐，便于前端拦截器解析字段名。"""
    return JSONResponse(
        {
            "error": {
                "code": "VALIDATION_ERROR",
                "message": "请求参数校验失败",
                "details": {"errors": exc.errors()},
            }
        },
        status_code=422,
    )


# 每个 router 自带 require_perm/get_principal 依赖；这里只负责挂载顺序与前缀。
for r in (
    auth_lark.router,
    auth_local.router,
    session_route.router,
    permissions.router,
    tokens.router,
    tables.router,
    asset_graph.router,
    introspect.router,
    content.router,
    system_prompts.router,
    workflows.router,
    role_packs.router,
    feedback.router,
    feedback_materials.router,
    audit.router,
    analytics.router,
    system_agents.router,
    change_proposals.router,
    plugin_builds.router,
    admin_users.router,
    admin_roles.router,
    user_preferences.router,
    data_apps.router,
):
    app.include_router(r, prefix="/admin/api/v1")


# 前端 SPA：构建产物在 src/vangogh/admin/web/dist/，由本进程同端口提供。
# API 路由已先于此处注册，FastAPI 会优先匹配 /admin/api/v1/*，不会被 SPA fallback 抢占。
_WEB_DIST = Path(__file__).resolve().parent / "web" / "dist"

if _WEB_DIST.exists():
    app.mount(
        "/admin/assets",
        StaticFiles(directory=_WEB_DIST / "assets"),
        name="admin-assets",
    )

    @app.get("/admin", include_in_schema=False)
    @app.get("/admin/{full_path:path}", include_in_schema=False)
    async def _spa(full_path: str = "") -> FileResponse:
        # public/ 下的根级静态文件（favicon.svg / favicon.ico / apple-touch-icon.png）
        # 构建后落在 dist 根目录；只认 dist 根目录内的真实文件，其余一律回 SPA 入口
        if full_path and "/" not in full_path:
            candidate = (_WEB_DIST / full_path).resolve()
            if candidate.parent == _WEB_DIST.resolve() and candidate.is_file():
                return FileResponse(candidate)
        return FileResponse(_WEB_DIST / "index.html")


def run() -> None:
    import uvicorn

    cfg = get_config()
    uvicorn.run(
        "vangogh.admin.server:app",
        host=cfg.server.host,
        port=cfg.admin.port,
        reload=False,
    )
