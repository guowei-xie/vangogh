-- ============================================================
-- 虚构电商示范模板 · 月度目标追踪（按下单月）
--   * month 取自 LEFT(o.order_date, 7)（下单月份）
--   * 含全部渠道组（不过滤退款单）
--   * 与 sql_ecom_goal_tracking_channel_group 互补：后者按渠道组筛选 + 剔除退款单
-- 参数化：
--   * month_prefix_list (list[str], 默认 ['2026-01','2026-02','2026-03','2026-04','2026-05'])
--     控制 LEFT(o.order_date, 7) IN (...) 的月份范围；按需传入 ['2025-05','2026-05'] 做同比
-- ============================================================
WITH order_info AS (
    SELECT
        LEFT(o.order_date, 7) AS month,
        c.channel_group,
        o.category,
        COUNT(DISTINCT o.order_id) AS order_cnt,
        SUM(o.gmv) AS gmv,
        SUM(o.pay_amount) AS pay_amount
    FROM dwd_order_detail o
    LEFT JOIN dim_channel c
        ON o.channel_code = c.channel_code
        AND c.dt = strftime(CURRENT_DATE - INTERVAL 1 DAY, '%Y-%m-%d')
    WHERE
        o.dt = strftime(CURRENT_DATE - INTERVAL 1 DAY, '%Y-%m-%d')
        AND (o.category NOT LIKE '%赠品%' AND o.category NOT LIKE '%测试%')
        AND LEFT(o.order_date, 7) IN ({% for p in month_prefix_list %}'{{ p }}'{% if not loop.last %}, {% endif %}{% endfor %})
    GROUP BY
        LEFT(o.order_date, 7),
        c.channel_group,
        o.category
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
    o.category,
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
    o.category,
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
