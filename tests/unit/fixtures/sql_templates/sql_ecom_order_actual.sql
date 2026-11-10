select
    platform as "下单平台"
    ,case
        when regexp_matches(category, '赠品') or (is_refund = 1 and pay_amount = 0) then '零元单'
        else category
    end as "品类"
    ,product_id
    ,case
        when regexp_matches(channel_code, '^search_') then '搜索广告'
        when regexp_matches(channel_code, '^feed_') then '信息流'
        else channel_code
    end as "渠道大类"
    ,case
        when channel_code in ('kol_live', 'kol_video') then '达人'
        when channel_code in ('app_organic') then '自然流量'
        when channel_code in ('referral') then '老带新'
        when regexp_matches(channel_code, 'coupon') then '券包'
        else '其它'
    end as "流量来源"
    ,case when city in ('上海', '北京') then '一线' else COALESCE(city, '未知') end as "城市分层"
    ,order_date as "下单日期"
    ,count(distinct order_id) as "订单量"
    ,count(distinct user_id) as "买家数"
    ,count(distinct case when is_refund = 1 then order_id else null end) as "退款单量"
    ,count(distinct order_id) - count(distinct case when is_refund = 1 then order_id else null end) as "有效订单量"
    ,sum(quantity) as "件数"
    ,sum(gmv) as "GMV"
    ,sum(discount_amount) as "优惠金额"
    ,sum(pay_amount) as "实付金额"
    ,sum(refund_amount) as "退款金额"
    ,sum(pay_amount) / count(distinct order_id) as "客单价"
    ,sum(quantity) / count(distinct order_id) as "件单价"
    ,case when sum(pay_amount) = 0 then 0 else sum(refund_amount) / sum(pay_amount) end as "金额退款率"
from dwd_order_detail
where dt = strftime(CURRENT_DATE - INTERVAL 1 DAY, '%Y-%m-%d')
    and regexp_matches(order_date, '2025-(0[1-9]|1[0-2])|2026-(0[1-9]|1[0-2])')
    and not regexp_matches(category, '测试|内部')
    and not regexp_matches(order_date, '2026-02-30')
group by all
