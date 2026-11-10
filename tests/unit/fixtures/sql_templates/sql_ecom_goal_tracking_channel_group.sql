-- ============================================================
-- 虚构电商示范模板 · 渠道组目标追踪（按渠道组筛选）
--   * channel_group 取自 dim_channel（渠道维表）
--   * 剔除整单退款（is_refund = 0）
--   * 与 sql_ecom_goal_tracking_month 互补：后者按月份范围、含全部渠道组
-- 参数化：
--   * channel_group_list (list[str], 默认 ['自营渠道'])
--     控制 c.channel_group IN (...) 的渠道组范围；中文值原样传入
-- ============================================================
WITH order_info AS (
    SELECT
        LEFT(o.order_date, 7) AS month,
        c.channel_group,
        o.platform,
        COUNT(DISTINCT o.order_id) AS order_cnt,
        SUM(o.gmv) AS gmv,
        SUM(o.pay_amount) AS pay_amount
    FROM dwd_order_detail o
    LEFT JOIN dim_channel c
        ON o.channel_code = c.channel_code
        AND c.dt = strftime(CURRENT_DATE - INTERVAL 1 DAY, '%Y-%m-%d')
    WHERE
        o.dt = strftime(CURRENT_DATE - INTERVAL 1 DAY, '%Y-%m-%d')
        AND o.category NOT IN ('赠品','测试品类')
        AND o.is_refund = 0
        AND c.channel_group IN ({% for p in channel_group_list %}'{{ p }}'{% if not loop.last %}, {% endif %}{% endfor %})
    GROUP BY
        LEFT(o.order_date, 7),
        c.channel_group,
        o.platform
),
goal_info AS (
    SELECT
        month,
        channel_group,
        SUM(gmv_target) AS gmv_target,
        SUM(order_target) AS order_target
    FROM ads_sales_target
    GROUP BY
        month,
        channel_group
)
SELECT
    COALESCE(o.month, g.month) AS month,
    COALESCE(o.channel_group, g.channel_group) AS channel_group,
    o.platform,
    o.order_cnt,
    o.gmv,
    o.pay_amount,
    g.gmv_target,
    g.order_target
FROM order_info o
LEFT JOIN goal_info g
    ON o.month = g.month
    AND o.channel_group = g.channel_group

UNION ALL

SELECT
    COALESCE(o.month, g.month) AS month,
    COALESCE(o.channel_group, g.channel_group) AS channel_group,
    o.platform,
    o.order_cnt,
    o.gmv,
    o.pay_amount,
    g.gmv_target,
    g.order_target
FROM order_info o
RIGHT JOIN goal_info g
    ON o.month = g.month
    AND o.channel_group = g.channel_group
WHERE o.month IS NULL
