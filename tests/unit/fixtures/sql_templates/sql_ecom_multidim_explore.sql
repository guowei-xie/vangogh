-- ============================================================
-- 虚构电商示范模板 · 多维指标探查 SQL
-- 订单明细宽表：dwd_order_detail
-- 字段词典 / 默认锚点：[[mth_ecom_field_dictionary]]
-- 率公式口径：[[mth_ecom_rate_formulas]]
-- ============================================================
WITH base AS (
    SELECT *
    FROM dwd_order_detail
    WHERE 1=1
      {% if latest_dt_only %}
      AND dt = (SELECT MAX(dt) FROM dwd_order_detail)
      {% endif %}
      AND {{ date_col }} >= '{{ start_date }}'
      AND {{ date_col }} <= '{{ end_date }}'
      AND platform IN ({% for v in platform_list %}'{{ v }}'{% if not loop.last %}, {% endif %}{% endfor %})
      AND category IN ({% for v in category_list %}'{{ v }}'{% if not loop.last %}, {% endif %}{% endfor %})
      AND channel_code IN ({% for v in channel_code_list %}'{{ v }}'{% if not loop.last %}, {% endif %}{% endfor %})
      AND is_refund IN ({% for v in is_refund_list %}'{{ v }}'{% if not loop.last %}, {% endif %}{% endfor %})
      {% if city_filter %}
      AND city IN ({% for v in city_filter %}'{{ v }}'{% if not loop.last %}, {% endif %}{% endfor %})
      {% endif %}
      {% if product_id_filter %}
      AND product_id IN ({% for v in product_id_filter %}'{{ v }}'{% if not loop.last %}, {% endif %}{% endfor %})
      {% endif %}
)
SELECT
    {% for c in group_by_cols %}{{ c }}{% if not loop.last %}, {% endif %}{% endfor %}
    -- ---- 量指标 ----
    , COUNT(DISTINCT user_id)                       AS 买家数
    , COUNT(DISTINCT order_id)                      AS 订单量
    , SUM(quantity)                                 AS 件数
    , SUM(gmv)                                      AS GMV
    , SUM(discount_amount)                          AS 优惠金额
    , SUM(pay_amount)                               AS 实付金额
    , SUM(refund_amount)                            AS 退款金额
    , SUM(is_refund)                                AS 退款单数
    -- ---- 率指标（先聚合后相除；口径 mth_ecom_rate_formulas） ----
    , SUM(pay_amount)      * 1.0 / NULLIF(COUNT(DISTINCT order_id), 0)  AS 客单价
    , SUM(quantity)        * 1.0 / NULLIF(COUNT(DISTINCT order_id), 0)  AS 件单价
    , SUM(discount_amount) * 1.0 / NULLIF(SUM(gmv), 0)                  AS 折扣率
    , SUM(refund_amount)   * 1.0 / NULLIF(SUM(pay_amount), 0)           AS 金额退款率
    , SUM(is_refund)       * 1.0 / NULLIF(COUNT(DISTINCT order_id), 0)  AS 订单退款率
FROM base
GROUP BY {% for c in group_by_cols %}{{ c }}{% if not loop.last %}, {% endif %}{% endfor %}
ORDER BY {% for c in group_by_cols %}{{ c }}{% if not loop.last %}, {% endif %}{% endfor %}
