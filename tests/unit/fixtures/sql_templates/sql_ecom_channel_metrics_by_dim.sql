-- ============================================================
-- 虚构电商示范模板 · 渠道经营指标 · 参数化多维聚合 SQL
-- 底表：dwd_order_detail（订单明细粒度，一行一个 order_id × product_id）
-- 指标口径引用：
--   [[mq_ecom_gmv]] [[mq_ecom_order_cnt]] [[mq_ecom_refund_rate]] [[mq_ecom_aov]]
-- 用途：按 渠道 × 品类 × 平台 × 城市 / 自定义维度分组
-- 输出：订单量、买家数、GMV、实付、退款额、客单价、退款率、折扣率
-- 率类均基于汇总分子分母重算，禁止行级率算术平均
-- ============================================================
WITH base AS (
    SELECT *
    FROM dwd_order_detail
    WHERE 1=1
      {% if latest_dt_only %}
      AND dt = (SELECT MAX(dt) FROM dwd_order_detail)
      {% else %}
      AND dt = '{{ dt }}'
      {% endif %}
      {% if channel_code_list %}
      AND channel_code IN ({% for v in channel_code_list %}'{{ v }}'{% if not loop.last %}, {% endif %}{% endfor %})
      {% endif %}
      {% if category_list %}
      AND category IN ({% for v in category_list %}'{{ v }}'{% if not loop.last %}, {% endif %}{% endfor %})
      {% endif %}
      {% if platform_list %}
      AND platform IN ({% for v in platform_list %}'{{ v }}'{% if not loop.last %}, {% endif %}{% endfor %})
      {% endif %}
      {% if city_list %}
      AND city IN ({% for v in city_list %}'{{ v }}'{% if not loop.last %}, {% endif %}{% endfor %})
      {% endif %}
)
SELECT
    {% for c in group_by_cols %}{{ c }}{% if not loop.last %}, {% endif %}{% endfor %}
    -- ---- 规模 ----
    , COUNT(DISTINCT order_id)                                                    AS 订单量
    , COUNT(DISTINCT user_id)                                                     AS 买家数
    , SUM(gmv)                                                                    AS GMV
    , SUM(pay_amount)                                                             AS 实付金额
    , SUM(refund_amount)                                                          AS 退款金额
    -- ---- 效率 ----
    , SUM(pay_amount) * 1.0 / NULLIF(COUNT(DISTINCT order_id), 0)                 AS 客单价
    , SUM(refund_amount) * 1.0 / NULLIF(SUM(pay_amount), 0)                       AS 退款率
    , SUM(discount_amount) * 1.0 / NULLIF(SUM(gmv), 0)                            AS 折扣率
FROM base
GROUP BY {% for c in group_by_cols %}{{ c }}{% if not loop.last %}, {% endif %}{% endfor %}
ORDER BY GMV DESC
