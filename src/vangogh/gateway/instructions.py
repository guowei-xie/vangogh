"""MCP 握手返回的服务使用说明（initialize.result.instructions）。

客户端（Claude Code、Codex）会把它当作这组工具的总说明交给模型，所以「怎么选角色、
按什么顺序调、SQL 有哪些硬规则、出错怎么办」写在这里一处；工具说明和参数说明只讲
各自的细节。

``ROLE_CODE_RULE`` 是角色选择规则的唯一出处：说明正文与客户端的取数入口（/vangogh:ask、vangogh-ask 技能）都用这一句
（各工具的 role_code 参数说明只放短句 ``ROLE_CODE_BRIEF`` 指回这里，免得同一句在 tools/list
里重复六遍）（客户端那边是同一句的副本，由测试保证一致）。
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from vangogh.common.config import get_config

ROLE_CODE_RULE = (
    "role_code 必须逐字使用 list_role_packs 返回的角色编码；只有一个角色时一律用它；"
    "多个角色时能从问题明确判断就直接选用并在回复里说明用了哪个，拿不准先问用户。"
)

ROLE_CODE_BRIEF = "角色编码，逐字使用 list_role_packs 返回的 code；选择规则见服务说明"

#: 本地业务库的方言写法，按 [business_db] engine 选用；工具参数说明与这里同一口径
LOCAL_DIALECT_RULES = {
    "mysql": "按 MySQL 方言写：列名和别名需要引号时用反引号，字符串用单引号，不要用双引号；表名不带库名前缀",
    "duckdb": "按 DuckDB 方言写：列名和别名需要引号时用双引号，字符串用单引号，不要用反引号",
}


def local_dialect_rule() -> str:
    return LOCAL_DIALECT_RULES[get_config().business_db.engine]


_TEMPLATE = Path(__file__).with_name("instructions.md")


@lru_cache(maxsize=1)
def _template_text() -> str:
    return _TEMPLATE.read_text(encoding="utf-8")


def server_instructions() -> str:
    # 结果上限的数字每次按当前配置渲染（不缓存）：运营调了 config.ini 并重载后说明跟着变，
    # 不会拿旧数字误导模型
    cfg = get_config().business_limits
    return (
        _template_text()
        .replace("{role_code_rule}", ROLE_CODE_RULE)
        .replace("{local_dialect_rule}", local_dialect_rule())
        .replace("{default_limit}", str(cfg.mcp_default_limit))
        .replace("{max_rows}", str(cfg.row_limit))
        .replace("{max_kb}", str(max(1, round(cfg.mcp_max_result_bytes / 1024))))
        .strip()
    )
