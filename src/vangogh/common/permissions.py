"""后台 RBAC 权限注册表。

权限码为应用侧常量，不入库；`vangogh_admin_role_permissions` 表只存 code 字符串。
新增/调整模块时，改这里一处即可：
- 后端：`require_perm("xxx.read|write")` 用到的就是这些 code。
- 前端：`GET /admin/api/v1/permissions` 直接返回 grouped_for_picker()，权限选择器据此渲染。
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Literal

PermAction = Literal["read", "write"]


@dataclass(frozen=True)
class Permission:
    module: str
    action: PermAction
    code: str
    label_cn: str
    module_label_cn: str


ALL_PERMISSIONS: tuple[Permission, ...] = (
    Permission("tokens",             "read",  "tokens.read",             "Token 查看",                "访问治理 · Token"),
    Permission("tokens",             "write", "tokens.write",            "Token 增改/撤销",           "访问治理 · Token"),
    Permission("role_packs",         "read",  "role_packs.read",         "角色包查看",                "访问治理 · 角色包"),
    Permission("role_packs",         "write", "role_packs.write",        "角色包增改/发布/删除/绑定运营", "访问治理 · 角色包"),
    Permission("system_agents",      "read",  "system_agents.read",      "全局 Agent 查看",           "访问治理 · 全局 Agent"),
    Permission("system_agents",      "write", "system_agents.write",     "全局 Agent 增改/发布/归档", "访问治理 · 全局 Agent"),
    Permission("tables",             "read",  "tables.read",             "表元数据查看",              "内容资产 · 表元数据"),
    Permission("tables",             "write", "tables.write",            "表元数据同步/编辑",         "内容资产 · 表元数据"),
    # 业务库 ad-hoc 只读 SQL 探查：比 tables.read 危险（能直接读到行级数据），独立授权。
    Permission("business_db",        "read",  "duckdb.query",            "业务库只读 SQL 探查",       "内容资产 · 业务库探查"),
    Permission("content_assets",     "read",  "content_assets.read",     "内容资产查看",              "内容资产 · 内容仓库（指标/方法/SQL/提示词/工作流）"),
    Permission("content_assets",     "write", "content_assets.write",    "内容资产增改/启停",         "内容资产 · 内容仓库（指标/方法/SQL/提示词/工作流）"),
    Permission("asset_graph",        "read",  "asset_graph.read",        "资产全景查看",              "内容资产 · 资产全景"),
    Permission("feedback",           "read",  "feedback.read",           "反馈池查看",                "运营 · 反馈池"),
    Permission("feedback",           "write", "feedback.write",          "反馈采纳/忽略",             "运营 · 反馈池"),
    Permission("feedback_materials", "read",  "feedback_materials.read", "素材池查看",                "运营 · 素材池"),
    Permission("feedback_materials", "write", "feedback_materials.write","素材推提案/归档/恢复",      "运营 · 素材池"),
    Permission("change_proposals",   "read",  "change_proposals.read",   "提案池查看",                "运营 · 提案池"),
    Permission("change_proposals",   "write", "change_proposals.write",  "提案修订/选中/应用/拒绝",   "运营 · 提案池"),
    Permission("audit",              "read",  "audit.read",              "审计中心查看",              "运营 · 审计中心"),
    Permission("analytics",          "read",  "analytics.read",          "运营分析查看",              "运营 · 运营分析"),
    # code 保留 plugin_builds.*（已落库授权，改名即失效；也是 code == module.action 这条
    # 不变量的一员）；2026-08 撤掉 write 档后该模块只读，展示名改为「插件包发放」。
    Permission("plugin_builds",      "read",  "plugin_builds.read",      "插件包通道查看",            "发布 · 插件包发放"),
    Permission("admin_users",        "read",  "admin_users.read",        "后台用户查看/令牌查看",      "系统 · 后台用户"),
    Permission("admin_users",        "write", "admin_users.write",       "后台用户增改/授权/启停/令牌签发", "系统 · 后台用户"),
    Permission("admin_roles",        "read",  "admin_roles.read",        "后台角色查看",              "系统 · 后台角色"),
    Permission("admin_roles",        "write", "admin_roles.write",       "后台角色增改/删除",         "系统 · 后台角色"),
    Permission("user_preferences",   "read",  "user_preferences.read",   "个人偏好（只读）",          "运营 · 用户偏好"),
    Permission("data_apps",          "read",  "data_apps.read",          "数据应用查看",              "访问治理 · 数据应用"),
    Permission("data_apps",          "write", "data_apps.write",         "数据应用增改/Key 签发/试跑", "访问治理 · 数据应用"),
    # 远程数据源（config.ini [data_source.*]，出向取数）：config 是真源，后台只有
    # 「查看/健康检查」与「表元数据同步」两档，没有 CRUD。
    Permission("data_sources",       "read",  "data_sources.read",       "数据源查看/健康检查",       "内容资产 · 远程数据源"),
    Permission("data_sources",       "write", "data_sources.write",      "数据源表元数据同步",        "内容资产 · 远程数据源"),
)

PERMISSION_CODES: frozenset[str] = frozenset(p.code for p in ALL_PERMISSIONS)
PERMISSION_BY_CODE: dict[str, Permission] = {p.code: p for p in ALL_PERMISSIONS}

# 内置「角色运营」后台角色：给账号绑定角色包（RolePackOperator）时自动挂载、解绑时自动卸载，
# 权限码集合以此常量为准（绑定时 get-or-create 并全量对齐，见 admin/services/role_pack_operator_svc.py）。
# 该角色不可在后台手动修改/删除（admin_role_svc 守护）。
BUILTIN_OPERATOR_ROLE_CODE = "role_pack_operator"
BUILTIN_OPERATOR_ROLE_NAME = "角色运营"
BUILTIN_OPERATOR_ROLE_PERMS: frozenset[str] = frozenset({
    "asset_graph.read",  # 资产全景：绑定运营只看本角色子图（路由侧裁剪）
    "content_assets.read",  # 默认可查看内容资产（指标/方法/SQL/提示词/工作流），便于审批时对照现状
    # 以下五个让绑定运营能走完「提案 → apply → 组装版本 → 发布」；范围收敛不靠权限码，
    # 靠 admin/services/scope_svc.py：提案与角色包只见本角色，角色包写动作只放开
    # OPERATOR_ROLE_PACK_ACTIONS，新版本的表范围不得超出已发布版本。
    # 刻意不给 content_assets.write / tables.write / duckdb.query：资产变更只走提案。
    "change_proposals.read",
    "change_proposals.write",
    "role_packs.read",
    "role_packs.write",
    "tables.read",  # 表元数据只读：组装版本、写 SQL 模板要对照列
    "feedback.read",
    "feedback.write",
    "feedback_materials.read",
    "feedback_materials.write",
})


def grouped_for_picker() -> list[dict[str, object]]:
    """模块分组的权限清单，供前端权限选择器一次性渲染。

    按 ALL_PERMISSIONS 声明顺序保留模块顺序（dict.fromkeys 保证稳定）。
    """
    buckets: dict[str, list[dict[str, str]]] = defaultdict(list)
    module_label: dict[str, str] = {}
    for p in ALL_PERMISSIONS:
        buckets[p.module].append({"code": p.code, "action": p.action, "label_cn": p.label_cn})
        module_label.setdefault(p.module, p.module_label_cn)
    return [
        {
            "module": m,
            "module_label_cn": module_label[m],
            "permissions": buckets[m],
        }
        for m in dict.fromkeys(p.module for p in ALL_PERMISSIONS)
    ]


def validate_codes(codes: list[str]) -> None:
    """对入库前的权限码做白名单校验；未知码立即抛 400，避免脏数据残留在 role_permissions。"""
    from vangogh.common.errors import VangoghError

    bad = sorted(set(codes) - PERMISSION_CODES)
    if bad:
        raise VangoghError(
            "UNKNOWN_PERMISSION",
            f"未知权限码: {bad}",
            400,
            details={"unknown": bad},
        )
