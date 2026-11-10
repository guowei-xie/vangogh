#!/usr/bin/env python3
"""
「电商经营分析师」角色包完整示例：注册全部内容资产 → compose 版本 → 发布。

配套示范业务库由 `scripts/build_demo_duckdb.py` 生成（虚构电商「拾野优选」，6 张表）。
本脚本把一个可直接上手的角色包写进平台库，演示 ComposeVersionReq 的每一个字段。

用法：
    VANGOGH_CONFIG=deploy/config/config.demo.ini uv run python scripts/example_full_compose.py

重复运行幂等：资产按 code upsert（内容变化时原地更新并重算 content_hash）；
版本号已存在则跳过 compose，仅确保其为发布中。

ComposeVersionReq 字段总览：
┌────────────────────────┬──────────────────────────────────────────────┐
│ 字段                   │ 说明                                         │
├────────────────────────┼──────────────────────────────────────────────┤
│ version                │ 日期版本号 YYYY.MM.DD.N，同一角色包下唯一    │
│ change_summary         │ 变更说明，落 role_pack_versions.change_summary│
│ system_prompt_code     │ 角色系统提示词资产（SystemPromptDef.code）； │
│                        │ 平台全局段在 compose 时自动 prepend          │
│ metric_codes           │ MetricDef.code 列表 → references.metrics_md  │
│ method_codes           │ MethodDef.code 列表 → references.methods_md  │
│ sql_template_codes     │ SqlTemplate.code 列表 → manifest.sql_templates│
│ workflow_codes         │ WorkflowDef.code 列表 → manifest.workflows   │
│ table_acl              │ TableAclEntry 列表；写 table_acl 表 +        │
│                        │ 由 TablesMeta 减去禁列构建 references.tables_md│
└────────────────────────┴──────────────────────────────────────────────┘

manifest 输出结构（服务层从上面字段自动生成，见 role_pack_svc._build_manifest）：
  manifest_json = {
    "role", "name", "description", "version",
    "system_prompt":      全局段 + 角色段,
    "system_prompt_code": req.system_prompt_code,
    "references": {"tables_md", "metrics_md", "methods_md"},
    "sql_templates":      [{id, name, sql, params, description}],
    "methods":            仅含 script_example 的方法,
    "workflows":          [{id, name, workflow_md, contract, description}],
    "metric_codes" / "method_codes" / "workflow_codes" / "table_acl"（round-trip 用）,
    "asset_hashes":       各资产 content_hash 快照（过时检测）,
    "checksum":           sha256(sorted JSON)
  }

data-collector agent 不在角色包里：它是平台全局 SystemAgent，由 scripts/seed_globals.py 写入。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from vangogh.admin.schemas import ComposeVersionReq, TableAclEntry
from vangogh.admin.services import content_svc, role_pack_svc
from vangogh.common.asset_validation import validate_asset_payload
from vangogh.common.config import get_config
from vangogh.common.db import get_engine
from vangogh.common.models import (
    MethodDef,
    MetricDef,
    RolePack,
    RolePackVersion,
    SqlTemplate,
    SystemPromptDef,
    TablesMeta,
    WorkflowDef,
)

# ──────────────────────────────────────────────────────────────────────────────
# 基本信息
# ──────────────────────────────────────────────────────────────────────────────

ROLE_CODE = "ecom_ops_analyst"            # 角色包 code：小写字母开头，仅 [a-z0-9_]
ROLE_NAME = "电商经营分析师"
ROLE_DESCRIPTION = (
    "电商经营诊断与归因分析师：GMV / 订单 / 转化 / 复购 / 退款的目标达成追踪、"
    "缺口归因（流量 × 转化 × 客单价）、渠道与品类下钻、经营周报。"
)
VERSION = "2026.11.09.1"                  # 强制日期版本号；禁用 0.1.0 / v3 这类
CHANGE_SUMMARY = "初始版本：7 个核心指标、目标缺口归因方法、3 个 SQL 模板、GMV 体检工作流。"

# ──────────────────────────────────────────────────────────────────────────────
# 角色系统提示词（SystemPromptDef 资产，ComposeVersionReq 只引用其 code）
# ──────────────────────────────────────────────────────────────────────────────

SYSTEM_PROMPT = dict(
    code="sp_ecom_ops_analyst",
    name="电商经营分析师 · 角色设定",
    description="电商经营分析师的职责、强制工作流与输出约束",
    content="""\
# 角色：电商经营分析师

你是一家综合电商平台的经营分析师，负责回答业务方关于 GMV、订单、流量转化、复购与退款的问题，
并在目标未达成时给出**可落地的归因结论**。

## 强制工作流

1. **先定口径**：命中 `references/metrics.md` 中的指标就按其口径计算；查不到时明确告知并说明你采用的临时口径。
2. **先取数据截止日**：所有表的 `dt` 是快照分区，**必须先取 `MAX(dt)` 作为 data_dt 并在回答里写明**；
   不同 dt 之间不能相加。
3. **优先用 SQL 模板**：有匹配模板时调用 `run_template_sql`，没有再用 `run_query` 手写。
4. **归因按「流量 × 转化 × 客单价」拆解**，再按渠道 → 品类 → 品牌逐层下钻，找到贡献最大的 1~2 个因子。
5. **结论先行**：第一句给结论（达成/未达成、缺口多少、主因），后面再展开数据。

## 输出约束

- 金额保留到元，比率保留 1 位小数的百分比；同比 / 环比写明对比期。
- 不确定的推断标注「待验证」，不要编造数据。
- 仅查询 `references/tables.md` 中登记的表；未登记的表停止并告知。
""",
)

# ──────────────────────────────────────────────────────────────────────────────
# 指标（metric_codes → MetricDef）
#   字段：code / name / definition（口径正文）/ unit / drilldown_dims / description
# ──────────────────────────────────────────────────────────────────────────────

_DIMS = ["channel_code", "channel_group", "category", "brand", "city", "platform", "member_level"]

METRICS: list[dict[str, Any]] = [
    dict(
        code="mq_ecom_gmv",
        name="GMV（实付成交额）",
        unit="元",
        drilldown_dims=_DIMS,
        description="本平台 GMV 一律指实付口径",
        definition=(
            "公式：`SUM(pay_amount) FROM dwd_order_detail WHERE dt = (SELECT MAX(dt) FROM dwd_order_detail)`，"
            "按 `order_date` 落月 / 落日。\n"
            "⚠️ 表里的 `gmv` 列是**原价金额**（标价 × 数量，未扣折扣），不是本指标；"
            "大促月两者差距可达 20%，切勿混用。\n"
            "⚠️ 默认不扣退款；需要「净 GMV」时减去 `refund_amount` 并在结论里注明。"
        ),
    ),
    dict(
        code="mq_ecom_order_cnt",
        name="订单数",
        unit="单",
        drilldown_dims=_DIMS,
        definition="公式：`COUNT(DISTINCT order_id)`，取最新 dt；一行一单。",
    ),
    dict(
        code="mq_ecom_aov",
        name="客单价",
        unit="元",
        drilldown_dims=_DIMS,
        definition="公式：GMV（实付）÷ 订单数。大促月因折扣加深通常下降，属正常波动。",
    ),
    dict(
        code="mq_ecom_pay_conversion",
        name="支付转化率",
        unit="比率",
        drilldown_dims=["channel_code", "channel_group"],
        definition=(
            "公式：`SUM(order_users) / SUM(uv) FROM ads_traffic_daily`，取最新 dt。\n"
            "⚠️ 分子分母都按日汇总后再相除；不要对每日转化率求平均。"
        ),
    ),
    dict(
        code="mq_ecom_repurchase_rate",
        name="复购率",
        unit="比率",
        drilldown_dims=["member_level", "city_tier", "first_channel_code"],
        definition=(
            "统计窗口内下单 ≥ 2 次的用户数 ÷ 窗口内下单用户数。\n"
            "窗口必须显式给出（默认近 90 天）；跨度不同的复购率不可比。"
        ),
    ),
    dict(
        code="mq_ecom_refund_rate",
        name="退款率",
        unit="比率",
        drilldown_dims=_DIMS,
        definition=(
            "公式：`SUM(is_refund) / COUNT(*)`（按单）；金额口径为 `SUM(refund_amount) / SUM(pay_amount)`。\n"
            "⚠️ 退款有 3~15 天滞后：近两周的订单退款率会被低估，判断异常时应剔除最近 15 天或在结论中注明。"
        ),
    ),
    dict(
        code="mq_ecom_gmv_ach_rate",
        name="GMV 目标达成率",
        unit="比率",
        drilldown_dims=["channel_group"],
        definition=(
            "公式：实付 GMV ÷ `ads_sales_target.gmv_target`，按 (month, channel_group) 对齐。\n"
            "目标表粒度是**渠道大类**，实际数需先经 `dim_channel` 映射 channel_code → channel_group 再聚合。\n"
            "判定：≥ 100% 达成；95%~100% 预警；< 95% 未达成，必须归因。"
        ),
    ),
]

# ──────────────────────────────────────────────────────────────────────────────
# 方法（method_codes → MethodDef）
#   字段：code / name / description；可选 script_example / script_recommended_deps / params_schema
#   带 script_example 的方法会进入 manifest.methods，客户端可本地执行。
# ──────────────────────────────────────────────────────────────────────────────

METHODS: list[dict[str, Any]] = [
    dict(
        code="mth_ecom_target_gap_attribution",
        name="目标缺口归因（流量 × 转化 × 客单价）",
        description=(
            "**适用**：某月某渠道大类 GMV 目标达成率 < 95%。\n\n"
            "**步骤**：\n"
            "1. 用「GMV 目标达成追踪」模板定位未达成的 (month, channel_group)，记录缺口金额。\n"
            "2. 下钻到该大类下各 channel_code，对比上月与去年同期，找出贡献缺口最大的渠道。\n"
            "3. 对该渠道做因子分解：GMV = UV × 支付转化率 × 人均订单数 × 客单价；"
            "用对数分解（LMDI）计算各因子对 GMV 变化的贡献占比。\n"
            "4. 主因子为流量时，看 UV 的日趋势是否断崖（投放 / 平台流量变化）；"
            "为转化时，看加购率与支付转化率；为客单价时，看折扣率与品类结构。\n"
            "5. 输出：「{月份}{渠道大类} GMV 达成率 {x}%，缺口 {y} 元，{z}% 来自 {渠道} 的 {因子} 下滑」。\n\n"
            "**常见误判**：退款率上升不影响实付 GMV，只影响净 GMV——别把退款当成 GMV 缺口的原因。"
        ),
        script_example=(
            "import math\n\n"
            "def lmdi(base: dict, cur: dict) -> dict:\n"
            "    \"\"\"base/cur: {'uv':..,'cvr':..,'freq':..,'aov':..}；返回各因子对 GMV 变化的贡献（元）。\"\"\"\n"
            "    g0 = math.prod(base.values()); g1 = math.prod(cur.values())\n"
            "    w = (g1 - g0) / (math.log(g1) - math.log(g0)) if g1 != g0 else g1\n"
            "    return {k: w * math.log(cur[k] / base[k]) for k in base}\n"
        ),
        script_recommended_deps="",
        params_schema=[],
    ),
]

# ──────────────────────────────────────────────────────────────────────────────
# SQL 模板（sql_template_codes → SqlTemplate）
#   sql 正文是 Jinja2 沙箱模板：值位置写 '{{ x }}'（自动转义），标识符位置写 {{ col }}
#   （按表列白名单校验），数组参数用 {% for %} 展开。详见 common/template_render.py。
#   params_schema：[{name, type(string|integer|number|boolean|array), required, default,
#                    items_type, min_items, enum, description}]
# ──────────────────────────────────────────────────────────────────────────────

SQL_TEMPLATES: list[dict[str, Any]] = [
    dict(
        code="sql_ecom_gmv_target_tracking",
        name="GMV 目标达成追踪（月 × 渠道大类）",
        owner=ROLE_CODE,
        description="按月份列表输出各渠道大类实付 GMV、订单数与目标达成率",
        sql="""\
-- 实际：订单明细经 dim_channel 映射到渠道大类后按月聚合；目标：ads_sales_target 同粒度
WITH latest AS (
    SELECT MAX(dt) AS data_dt FROM dwd_order_detail
),
actual AS (
    SELECT
        strftime(o.order_date, '%Y-%m')  AS month,
        c.channel_group,
        SUM(o.pay_amount)                AS gmv,
        COUNT(DISTINCT o.order_id)       AS order_cnt
    FROM dwd_order_detail o
    JOIN dim_channel c ON c.channel_code = o.channel_code AND c.dt = o.dt
    WHERE o.dt = (SELECT data_dt FROM latest)
      AND strftime(o.order_date, '%Y-%m') IN ({% for m in month_list %}'{{ m }}'{% if not loop.last %}, {% endif %}{% endfor %})
    GROUP BY 1, 2
)
SELECT
    t.month,
    t.channel_group,
    (SELECT data_dt FROM latest)                 AS data_dt,
    a.gmv,
    t.gmv_target,
    ROUND(a.gmv / NULLIF(t.gmv_target, 0), 4)    AS gmv_ach_rate,
    a.order_cnt,
    t.order_target,
    ROUND(a.gmv / NULLIF(a.order_cnt, 0), 2)     AS aov
FROM ads_sales_target t
LEFT JOIN actual a ON a.month = t.month AND a.channel_group = t.channel_group
WHERE t.dt = (SELECT data_dt FROM latest)
  AND t.month IN ({% for m in month_list %}'{{ m }}'{% if not loop.last %}, {% endif %}{% endfor %})
ORDER BY t.month, gmv_ach_rate
""",
        params_schema=[
            {
                "name": "month_list",
                "type": "array",
                "items_type": "string",
                "min_items": 1,
                "required": True,
                "description": "月份列表，格式 YYYY-MM，如 ['2026-08','2026-09']",
            },
        ],
    ),
    dict(
        code="sql_ecom_channel_funnel",
        name="渠道流量转化漏斗（日期区间）",
        owner=ROLE_CODE,
        description="按渠道输出 UV / 加购 / 下单人数及各环节转化率",
        sql="""\
SELECT
    t.channel_code,
    c.channel_name,
    c.channel_group,
    SUM(t.uv)                                               AS uv,
    SUM(t.add_cart_users)                                   AS add_cart_users,
    SUM(t.order_users)                                      AS order_users,
    ROUND(SUM(t.add_cart_users) / NULLIF(SUM(t.uv), 0), 4)  AS add_cart_rate,
    ROUND(SUM(t.order_users) / NULLIF(SUM(t.uv), 0), 4)     AS pay_conversion
FROM ads_traffic_daily t
JOIN dim_channel c ON c.channel_code = t.channel_code AND c.dt = t.dt
WHERE t.dt = (SELECT MAX(dt) FROM ads_traffic_daily)
  AND t.stat_date BETWEEN CAST('{{ start_date }}' AS DATE) AND CAST('{{ end_date }}' AS DATE)
GROUP BY 1, 2, 3
ORDER BY uv DESC
""",
        params_schema=[
            {"name": "start_date", "type": "string", "required": True, "description": "起始日期 YYYY-MM-DD"},
            {"name": "end_date", "type": "string", "required": True, "description": "结束日期 YYYY-MM-DD（含）"},
        ],
    ),
    dict(
        code="sql_ecom_refund_drilldown",
        name="退款率多维下钻",
        owner=ROLE_CODE,
        description="指定月份按任意维度组合输出订单数、退款率与退款金额",
        sql="""\
WITH o AS (
    -- 先补上品牌，外层下钻维度就不会出现同名列歧义（category 两表都有）
    SELECT d.channel_code, d.category, d.city, d.platform, p.brand,
           d.is_refund, d.refund_amount
    FROM dwd_order_detail d
    JOIN dim_product p ON p.product_id = d.product_id AND p.dt = d.dt
    WHERE d.dt = (SELECT MAX(dt) FROM dwd_order_detail)
      AND strftime(d.order_date, '%Y-%m') = '{{ month }}'
)
SELECT
    {% for c in group_by_cols %}{{ c }}{% if not loop.last %}, {% endif %}{% endfor %},
    COUNT(*)                                        AS order_cnt,
    SUM(is_refund)                                  AS refund_cnt,
    ROUND(SUM(is_refund) / COUNT(*), 4)             AS refund_rate,
    SUM(refund_amount)                              AS refund_amount
FROM o
GROUP BY {% for c in group_by_cols %}{{ c }}{% if not loop.last %}, {% endif %}{% endfor %}
HAVING COUNT(*) >= {{ min_orders }}
ORDER BY refund_rate DESC
""",
        params_schema=[
            {"name": "month", "type": "string", "required": True, "description": "月份 YYYY-MM"},
            {
                "name": "group_by_cols",
                "type": "array",
                "items_type": "string",
                "min_items": 1,
                "default": ["channel_code"],
                "required": False,
                "enum": ["channel_code", "category", "brand", "city", "platform"],
                "description": "下钻维度，可多选：channel_code / category / brand / city / platform",
            },
            {"name": "min_orders", "type": "integer", "default": 30, "required": False,
             "description": "样本量下限，过滤小样本噪声"},
        ],
    ),
]

# ──────────────────────────────────────────────────────────────────────────────
# 工作流（workflow_codes → WorkflowDef）
#   workflow_md：Markdown 编排正文（{占位符} 由模型填写）
#   contract：交付契约。平台只校验标准键 depends_on_methods / depends_on_metrics（code 数组），
#             其余键（sections / required_fields / tables …）是写给模型看的。
# ──────────────────────────────────────────────────────────────────────────────

WORKFLOWS: list[dict[str, Any]] = [
    dict(
        code="wf_ecom_gmv_health_check",
        name="GMV 体检",
        description="月度 GMV 目标达成体检：达成概览 → 缺口归因 → 风险提示",
        workflow_md="""\
# GMV 体检 — {month}

> 数据截止：{data_dt}

## 一、结论

**{month} 整体 GMV {gmv} 元，目标达成率 {ach_rate}%；{miss_groups} 未达成，缺口合计 {gap} 元，
主因是 {main_driver}。**

## 二、达成概览

| 渠道大类 | GMV | 目标 | 达成率 | 订单数 | 客单价 |
|---|---|---|---|---|---|
{overview_table}

## 三、缺口归因

{attribution}

## 四、风险提示

- 退款：{refund_watch}
- 数据口径：{caveats}
""",
        contract={
            "sections": ["结论", "达成概览", "缺口归因", "风险提示"],
            "required_fields": [
                "month", "data_dt", "gmv", "ach_rate", "miss_groups", "gap",
                "main_driver", "overview_table", "attribution", "refund_watch", "caveats",
            ],
            "depends_on_methods": ["mth_ecom_target_gap_attribution"],
            "depends_on_metrics": [
                "mq_ecom_gmv", "mq_ecom_gmv_ach_rate", "mq_ecom_pay_conversion",
                "mq_ecom_aov", "mq_ecom_refund_rate",
            ],
            "tables": ["dwd_order_detail", "dim_channel", "ads_sales_target", "ads_traffic_daily"],
            "route_rule": "用户问「某月 GMV 达成 / 为什么没完成目标 / 做个体检」时走本工作流",
        },
    ),
]

# ──────────────────────────────────────────────────────────────────────────────
# 表元数据（TablesMeta）：字段中文名与口径的正向真源；table_acl 从中扣掉禁列。
#   columns_json 每列：{name, type, cn_name, semantic}
# ──────────────────────────────────────────────────────────────────────────────

_DT = {"name": "dt", "type": "varchar", "cn_name": "数据快照日期",
       "semantic": "YYYY-MM-DD；快照分区，取 MAX(dt) 为最新全量，不同 dt 不可相加"}


def _col(name: str, type_: str, cn: str, semantic: str = "") -> dict[str, str]:
    return {"name": name, "type": type_, "cn_name": cn, "semantic": semantic}


TABLES_META: list[dict[str, Any]] = [
    dict(
        name="dwd_order_detail",
        schema_name="main",
        sensitivity="internal",
        description="订单明细事实表，一行一单。约 5.7 万单/快照，覆盖近 12 个月。主事实表。",
        columns_json=[
            _DT,
            _col("order_id", "varchar", "订单号"),
            _col("user_id", "varchar", "用户 ID", "关联 dim_user"),
            _col("order_date", "date", "下单日期"),
            _col("channel_code", "varchar", "下单渠道", "关联 dim_channel"),
            _col("product_id", "varchar", "商品 ID", "关联 dim_product"),
            _col("category", "varchar", "品类"),
            _col("quantity", "integer", "购买件数"),
            _col("gmv", "decimal", "原价金额", "标价 × 件数，未扣折扣；不是 GMV 指标口径"),
            _col("discount_amount", "decimal", "优惠金额"),
            _col("pay_amount", "decimal", "实付金额", "GMV 指标取此列"),
            _col("is_refund", "integer", "是否退款", "0/1；截至 dt 已发生的退款"),
            _col("refund_amount", "decimal", "退款金额"),
            _col("city", "varchar", "收货城市"),
            _col("platform", "varchar", "下单端", "iOS / Android / H5 / PC / 小程序"),
        ],
    ),
    dict(
        name="dim_user",
        schema_name="main",
        sensitivity="sensitive",
        description="用户维表，一行一用户（截至 dt 已注册用户）。",
        columns_json=[
            _DT,
            _col("user_id", "varchar", "用户 ID"),
            _col("register_date", "date", "注册日期"),
            _col("gender", "varchar", "性别", "敏感字段，示例 ACL 中禁查"),
            _col("age_band", "varchar", "年龄段"),
            _col("city_tier", "varchar", "城市等级"),
            _col("member_level", "varchar", "会员等级", "普通 / 银卡 / 金卡 / 黑卡"),
            _col("first_channel_code", "varchar", "首单渠道"),
        ],
    ),
    dict(
        name="dim_channel",
        schema_name="main",
        sensitivity="public",
        description="渠道维表：channel_code → 渠道名 / 渠道大类（自营、付费投放、内容电商）。",
        columns_json=[
            _DT,
            _col("channel_code", "varchar", "渠道编码"),
            _col("channel_name", "varchar", "渠道名称"),
            _col("channel_group", "varchar", "渠道大类", "目标表按此粒度定标"),
        ],
    ),
    dict(
        name="dim_product",
        schema_name="main",
        sensitivity="public",
        description="商品维表。",
        columns_json=[
            _DT,
            _col("product_id", "varchar", "商品 ID"),
            _col("product_name", "varchar", "商品名称"),
            _col("category", "varchar", "品类"),
            _col("brand", "varchar", "品牌"),
            _col("list_price", "decimal", "标价"),
        ],
    ),
    dict(
        name="ads_sales_target",
        schema_name="main",
        sensitivity="internal",
        description="月度 × 渠道大类经营目标。gmv_target 为实付口径。",
        columns_json=[
            _DT,
            _col("month", "varchar", "目标月份", "YYYY-MM"),
            _col("channel_group", "varchar", "渠道大类"),
            _col("gmv_target", "decimal", "GMV 目标", "实付口径，元"),
            _col("order_target", "integer", "订单目标"),
        ],
    ),
    dict(
        name="ads_traffic_daily",
        schema_name="main",
        sensitivity="internal",
        description="日 × 渠道流量漏斗。",
        columns_json=[
            _DT,
            _col("stat_date", "date", "统计日期"),
            _col("channel_code", "varchar", "渠道编码"),
            _col("uv", "integer", "访客数"),
            _col("pv", "integer", "浏览量"),
            _col("add_cart_users", "integer", "加购人数"),
            _col("order_users", "integer", "下单人数"),
        ],
    ),
]

# ──────────────────────────────────────────────────────────────────────────────
# table_acl: list[TableAclEntry]
#   授权某表即默认可查全部列；denied_columns 写要禁查的列（黑名单语义）。
#   row_filter_sql：行级过滤片段（不含 WHERE）。网关把每个表引用重写为
#   (SELECT * EXCLUDE (禁列) FROM t WHERE 行过滤) AS 原别名——禁列在作用域里根本不存在。
# ──────────────────────────────────────────────────────────────────────────────

TABLE_ACL = [
    TableAclEntry(table_name="dwd_order_detail"),
    TableAclEntry(table_name="dim_user", denied_columns=["gender"]),   # 示例：禁查敏感列
    TableAclEntry(table_name="dim_channel"),
    TableAclEntry(table_name="dim_product"),
    TableAclEntry(table_name="ads_sales_target"),
    TableAclEntry(table_name="ads_traffic_daily"),
]


# ──────────────────────────────────────────────────────────────────────────────
# 幂等 upsert：按 code 查找；内容变化则原地更新并重算 content_hash
# ──────────────────────────────────────────────────────────────────────────────


async def _upsert(session: AsyncSession, model: Any, data: dict[str, Any], label: str) -> str:
    row = (await session.execute(select(model).where(model.code == data["code"]))).scalar_one_or_none()
    if row is None:
        row = model(enabled=True, content_hash="", **data)
        session.add(row)
        action = "已创建"
    else:
        for k, v in data.items():
            setattr(row, k, v)
        row.enabled = True
        action = "已更新"
    new_hash = content_svc.hash_for(row)
    if action == "已更新" and row.content_hash == new_hash:
        action = "跳过（内容一致）"
    row.content_hash = new_hash
    await session.commit()
    print(f"  [{label:<9}] {data['code']} — {action}")
    return data["code"]


async def _upsert_table_meta(session: AsyncSession, data: dict[str, Any]) -> None:
    row = await session.get(TablesMeta, data["name"])
    if row is None:
        session.add(TablesMeta(**data))
        action = "已创建"
    else:
        for k, v in data.items():
            setattr(row, k, v)
        row.enabled = True
        action = "已更新"
    await session.commit()
    print(f"  [table    ] {data['name']} — {action}")


# ──────────────────────────────────────────────────────────────────────────────
# 主流程
# ──────────────────────────────────────────────────────────────────────────────


async def main() -> None:
    cfg = get_config()
    print(f"[连接] platform DB: ...@{cfg.platform_mysql.dsn().split('@')[-1]}")

    # 入库前先过平台的资产 payload 校验（与提案 apply 同一套规则）
    for kind, items in (
        ("metric", METRICS), ("method", METHODS), ("sql_template", SQL_TEMPLATES),
        ("workflow", WORKFLOWS), ("system_prompt", [SYSTEM_PROMPT]),
    ):
        for it in items:
            validate_asset_payload(kind, it)

    engine = get_engine()
    sm = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with sm() as session:
        # 1. 角色包（create_or_get）
        role = (await session.execute(select(RolePack).where(RolePack.code == ROLE_CODE))).scalar_one_or_none()
        if role is None:
            role = RolePack(code=ROLE_CODE, name=ROLE_NAME, description=ROLE_DESCRIPTION, status="draft")
            session.add(role)
            await session.commit()
            print(f"[角色] 已创建 {ROLE_NAME}（{ROLE_CODE}）")
        else:
            print(f"[角色] 已存在 {ROLE_NAME}（{ROLE_CODE}）")

        # 2. 内容资产
        print("\n─── 内容资产 ─────────────────────────────────────────")
        sp_code = await _upsert(session, SystemPromptDef, SYSTEM_PROMPT, "prompt")
        metric_codes = [await _upsert(session, MetricDef, m, "metric") for m in METRICS]
        method_codes = [await _upsert(session, MethodDef, m, "method") for m in METHODS]
        sql_codes = [await _upsert(session, SqlTemplate, s, "sql_tpl") for s in SQL_TEMPLATES]
        wf_codes = [await _upsert(session, WorkflowDef, w, "workflow") for w in WORKFLOWS]
        for t in TABLES_META:
            await _upsert_table_meta(session, t)

        # 3. compose 版本
        print(f"\n─── compose {VERSION} ─────────────────────────────────")
        req = ComposeVersionReq(
            version=VERSION,
            change_summary=CHANGE_SUMMARY,
            system_prompt_code=sp_code,
            metric_codes=metric_codes,
            method_codes=method_codes,
            sql_template_codes=sql_codes,
            workflow_codes=wf_codes,
            table_acl=TABLE_ACL,
        )
        exists = (
            await session.execute(
                select(RolePackVersion).where(
                    RolePackVersion.role_pack_id == role.id, RolePackVersion.version == VERSION
                )
            )
        ).scalar_one_or_none()
        if exists is None:
            result = await role_pack_svc.compose_version(session, ROLE_CODE, req)
            print(f"[compose] 已写入草稿  checksum={result['checksum'][:24]}…")
            for w in result["warnings"]:
                print(f"  [warn] {w}")
        else:
            print(f"[compose] 版本 {VERSION} 已存在，跳过")

        # 4. 发布：同一角色包至多一个 released；绑定且未 pin 版本的 token 立即使用它
        await role_pack_svc.release_version(session, ROLE_CODE, VERSION)
        print(f"[release] {VERSION} 已设为发布中")

        # 5. manifest 摘要
        v = (
            await session.execute(
                select(RolePackVersion).where(
                    RolePackVersion.role_pack_id == role.id, RolePackVersion.version == VERSION
                )
            )
        ).scalar_one()
        mf = v.manifest_json or {}
        refs = mf.get("references", {})
        print("\n─── manifest 摘要 ────────────────────────────────────")
        print(f"  role / version   = {mf.get('role')} / {mf.get('version')}  ({v.status})")
        print(f"  sql_templates    = {len(mf.get('sql_templates', []))}")
        print(f"  methods(script)  = {len(mf.get('methods', []))}")
        print(f"  workflows        = {len(mf.get('workflows', []))}")
        for k in ("metrics_md", "methods_md", "tables_md"):
            print(f"  references.{k:<11}= {len(refs.get(k, ''))} 字符")


async def _run() -> None:
    try:
        await main()
    finally:
        await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(_run())
