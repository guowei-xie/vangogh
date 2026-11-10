select
    c.user_id
    ,c.month as "下单月份"
    ,c.first_order_date as "当月首单日期"
    ,c.platform as "下单平台"
    ,c.category as "主力品类"
    ,c.channel_code
    ,c.order_rk
    ,case
        when c.order_rk = 1 then '新客首购'
        when c.order_rk = 2 then '二次复购'
        when c.order_rk = 3 then '三次复购'
        when c.order_rk >= 4 then '忠实老客'
        else '其它'
    end as "买家生命周期"
    ,case
        when c.order_rk = 1 then '首次购买'
        when c.platform = c.pre_platform and c.category = c.pre_category and c.channel_code = c.pre_channel_code then '原路复购'
        when c.platform = c.pre_platform and c.category = c.pre_category and c.channel_code <> c.pre_channel_code then '仅换渠道'
        when (c.platform <> c.pre_platform or c.category <> c.pre_category) and c.channel_code = c.pre_channel_code then '仅换品类'
        when (c.platform <> c.pre_platform or c.category <> c.pre_category) and c.channel_code <> c.pre_channel_code then '品渠双换'
        else '其它'
    end as "复购路径类型"
from
(
    select
        b.user_id
        ,b.month
        ,b.first_order_date
        ,b.platform
        ,b.category
        ,b.channel_code
        ,row_number() over (partition by user_id order by first_order_date) as order_rk
        ,lag(platform, 1, null) over (partition by user_id order by first_order_date) as pre_platform
        ,lag(category, 1, null) over (partition by user_id order by first_order_date) as pre_category
        ,lag(channel_code, 1, null) over (partition by user_id order by first_order_date) as pre_channel_code
    from
    (
        select
            a.*
            ,row_number() over (partition by user_id, month order by month_order_cnt desc) as rk
        from
        (
            select
                user_id
                ,LEFT(order_date, 7) as month
                ,min(order_date) as first_order_date
                ,platform
                ,category
                ,channel_code
                ,count(distinct order_id) as month_order_cnt
            from dwd_order_detail
            where dt = strftime(CURRENT_DATE - INTERVAL 1 DAY, '%Y-%m-%d')
                and regexp_matches(order_date, '2025-|2026-')
                and not regexp_matches(COALESCE(category, ''), '赠品')
                and not regexp_matches(channel_code, 'internal_test|staff_purchase')
            group by all
        ) a
    ) b
    where b.rk = 1
) c

