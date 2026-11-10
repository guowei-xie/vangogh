select
    t.stat_date as "统计日期"
    ,c.channel_group as "渠道组"
    ,case
        when regexp_matches(t.channel_code, '^search_') then '搜索广告'
        when regexp_matches(t.channel_code, '^feed_') then '信息流'
        when t.channel_code in ('kol_live', 'kol_video') then '达人'
        else t.channel_code
    end as "渠道大类"
    ,c.channel_name as "渠道名称"
    ,sum(t.uv) as "访客数"
    ,sum(t.pv) as "浏览量"
    ,sum(t.add_cart_users) as "加购人数"
    ,sum(t.order_users) as "下单人数"
    ,sum(t.pv) / sum(t.uv) as "人均浏览"
    ,sum(t.add_cart_users) / sum(t.uv) as "加购率"
    ,case when sum(t.add_cart_users) = 0 then 0 else sum(t.order_users) / sum(t.add_cart_users) end as "加购转化率"
    ,case when sum(t.uv) = 0 then 0 else sum(t.order_users) / sum(t.uv) end as "访客转化率"
from ads_traffic_daily t
left join dim_channel c
    on t.channel_code = c.channel_code
    and c.dt = strftime(CURRENT_DATE - INTERVAL 1 DAY, '%Y-%m-%d')
where t.dt = strftime(CURRENT_DATE - INTERVAL 1 DAY, '%Y-%m-%d')
    and regexp_matches(t.stat_date, '2025-|2026-')
    and not regexp_matches(COALESCE(c.channel_name, ''), '测试渠道')
group by all

