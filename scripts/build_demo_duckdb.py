#!/usr/bin/env python3
"""生成 vangogh 示范业务库：一家虚构的综合电商「拾野优选」近 12 个月经营数据。

所有品牌、城市、商品、渠道均为虚构；随机种子固定，重复运行结果逐字节一致。

用法：
    uv run python scripts/build_demo_duckdb.py                # 输出到 data/demo.duckdb
    uv run python scripts/build_demo_duckdb.py --out /tmp/x.duckdb --force

表（均带 dt 快照分区：dt 是「数据截至日」，**取 MAX(dt) 即最新全量**，
不同 dt 之间不能相加——这是示范角色包里反复强调的口径陷阱）：

  dwd_order_detail   订单明细（一行一单）
  dim_user           用户维表
  dim_channel        渠道维表
  dim_product        商品维表
  ads_sales_target   月度 × 渠道大类 GMV / 订单目标
  ads_traffic_daily  日 × 渠道 流量漏斗（UV / PV / 加购 / 下单人数）

内置的「数据故事」（供演示分析与归因）：
  1. 2026-09「内容电商」大类 GMV 未达标：直播带货（ch_live）当月流量骤降约 35%，
     转化率基本持平 —— 缺口来自流量而非转化。
  2. 2026-08 达人种草（ch_kol）退款率异常：集中在「美妆个护」品类的「露汐」品牌
     （一批次质量问题），退款率约 35%，其余品类正常。
  3. 2025-11 与 2026-06 两个大促月 GMV 峰值，折扣率同步升高、客单价被拉低。
  4. 小程序（ch_mini）支付转化率全年稳步提升；金卡/黑卡会员复购率显著高于普通会员。
"""
from __future__ import annotations

import argparse
import bisect
import csv
import random
import tempfile
from datetime import date, timedelta
from pathlib import Path

import duckdb

SEED = 20261109
START = date(2025, 11, 1)
SNAPSHOTS = [date(2026, 9, 30), date(2026, 10, 31), date(2026, 11, 9)]
N_USERS = 15000

CHANNELS = [
    # code, name, group, 日均基础单量, 基础转化率, 折扣基线
    ("ch_app", "自有 APP", "自营", 34, 0.045, 0.06),
    ("ch_mini", "小程序", "自营", 24, 0.030, 0.05),
    ("ch_search", "搜索广告", "付费投放", 22, 0.028, 0.08),
    ("ch_feed", "信息流广告", "付费投放", 18, 0.018, 0.10),
    ("ch_live", "直播带货", "内容电商", 26, 0.040, 0.15),
    ("ch_kol", "达人种草", "内容电商", 14, 0.022, 0.12),
]
CH = {c[0]: c for c in CHANNELS}

CATEGORIES = {
    "美妆个护": (["露汐", "澄沐", "青禾"], ["精华液", "面霜", "洁面乳", "防晒乳", "护手霜"], (59, 399)),
    "家居日用": (["木屿", "拾光"], ["收纳盒", "香薰机", "四件套", "保温杯", "抱枕"], (29, 499)),
    "食品饮料": (["鹿鸣", "青禾"], ["坚果礼盒", "挂耳咖啡", "花草茶", "燕麦片", "果干"], (19, 199)),
    "数码配件": (["北野", "星岚"], ["蓝牙耳机", "充电宝", "数据线", "手机支架", "机械键盘"], (39, 699)),
    "服饰鞋包": (["星岚", "拾光"], ["卫衣", "帆布包", "跑鞋", "羊毛围巾", "防晒衣"], (69, 599)),
    "母婴用品": (["澄沐", "鹿鸣"], ["婴儿湿巾", "辅食碗", "爬行垫", "儿童水杯", "安抚玩具"], (25, 299)),
}

CITIES = [
    # 虚构城市, 城市等级
    ("青川市", "一线"), ("云港市", "一线"), ("临溪市", "新一线"), ("南屿市", "新一线"),
    ("北岭市", "二线"), ("东澜市", "二线"), ("西泽市", "三线及以下"), ("白鹭市", "三线及以下"),
]
CITY_W = [16, 14, 13, 12, 12, 11, 11, 11]
MEMBER_LEVELS = [("普通", 70), ("银卡", 18), ("金卡", 9), ("黑卡", 3)]
MEMBER_REPEAT_W = {"普通": 1.0, "银卡": 1.8, "金卡": 3.2, "黑卡": 4.5}


def month_factor(d: date) -> float:
    """季节性：双 11、618 大促，春节前后低谷。"""
    m = (d.year, d.month)
    if m == (2025, 11):
        return 1.85 if 1 <= d.day <= 11 else 1.15
    if m == (2026, 6):
        return 1.7 if 1 <= d.day <= 18 else 1.1
    if m == (2026, 2):
        return 0.75
    if m == (2025, 12):
        return 1.1
    return 1.0


def promo_extra_discount(d: date) -> float:
    if (d.year, d.month) == (2025, 11) and d.day <= 11:
        return 0.12
    if (d.year, d.month) == (2026, 6) and d.day <= 18:
        return 0.10
    return 0.0


def channel_factor(ch: str, d: date) -> float:
    f = 1.0
    if ch == "ch_live" and (d.year, d.month) == (2026, 9):
        f *= 0.65  # 故事 1：直播流量骤降
    if ch == "ch_mini":
        months = (d.year - START.year) * 12 + d.month - START.month
        f *= 1.0 + 0.025 * months  # 故事 4：小程序稳步增长
    return f


def conv_rate(ch: str, d: date) -> float:
    base = CH[ch][4]
    if ch == "ch_mini":
        months = (d.year - START.year) * 12 + d.month - START.month
        base *= 1.0 + 0.03 * months
    return base


def build_dims(rng: random.Random):
    products = []
    pid = 1
    for cat, (brands, items, (lo, hi)) in CATEGORIES.items():
        for brand in brands:
            for item in items:
                price = round(rng.uniform(lo, hi) / 10) * 10 - 1
                products.append((f"P{pid:04d}", f"{brand}{item}", cat, brand, float(max(price, 9))))
                pid += 1

    users = []
    reg_start = date(2024, 1, 1)
    span = (SNAPSHOTS[-1] - reg_start).days
    for i in range(1, N_USERS + 1):
        reg = reg_start + timedelta(days=int(span * (rng.random() ** 0.8)))
        city, tier = rng.choices(CITIES, weights=CITY_W)[0]
        level = rng.choices([m[0] for m in MEMBER_LEVELS], weights=[m[1] for m in MEMBER_LEVELS])[0]
        users.append(
            dict(
                user_id=f"U{i:06d}",
                register_date=reg,
                gender=rng.choice(["女", "女", "男", "未知"]),
                age_band=rng.choices(["18-24", "25-30", "31-40", "41-50", "50+"], [18, 30, 30, 15, 7])[0],
                city=city,
                city_tier=tier,
                member_level=level,
                first_channel_code=rng.choices([c[0] for c in CHANNELS], [c[3] for c in CHANNELS])[0],
            )
        )
    users.sort(key=lambda u: u["register_date"])
    return products, users


def build_orders(rng: random.Random, products, users):
    reg_dates = [u["register_date"] for u in users]
    weights = [MEMBER_REPEAT_W[u["member_level"]] for u in users]
    cum_w = []
    acc = 0.0
    for w in weights:
        acc += w
        cum_w.append(acc)

    by_cat: dict[str, list] = {}
    for p in products:
        by_cat.setdefault(p[2], []).append(p)
    cat_names = list(by_cat)
    cat_w = [22, 18, 20, 14, 18, 8]

    orders = []
    traffic = []
    oid = 1
    d = START
    end = SNAPSHOTS[-1]
    while d <= end:
        weekend = 1.15 if d.weekday() >= 5 else 1.0
        for ch, _name, _grp, base, _conv, disc in CHANNELS:
            lam = base * month_factor(d) * weekend * channel_factor(ch, d)
            n = max(0, int(rng.gauss(lam, lam ** 0.5)))
            order_users = set()
            for _ in range(n):
                # 只从已注册用户里按会员权重抽，制造复购差异
                k = bisect.bisect_right(reg_dates, d)
                if k == 0:
                    continue
                u = users[bisect.bisect_left(cum_w, rng.random() * cum_w[k - 1])]
                if ch == "ch_kol" and (d.year, d.month) == (2026, 8) and rng.random() < 0.4:
                    # 故事 2：当月达人集中主推露汐，订单向其倾斜
                    p = rng.choice([x for x in by_cat["美妆个护"] if x[3] == "露汐"])
                    cat = p[2]
                else:
                    cat = rng.choices(cat_names, cat_w)[0]
                    p = rng.choice(by_cat[cat])
                qty = rng.choices([1, 2, 3], [78, 17, 5])[0]
                gmv = round(p[4] * qty, 2)
                dr = min(0.45, max(0.0, rng.gauss(disc + promo_extra_discount(d), 0.03)))
                discount = round(gmv * dr, 2)
                pay = round(gmv - discount, 2)
                refund_p = 0.05 if ch not in ("ch_live", "ch_kol") else 0.08
                if ch == "ch_kol" and (d.year, d.month) == (2026, 8) and p[3] == "露汐":
                    refund_p = 0.35  # 故事 2：批次质量问题
                is_refund = rng.random() < refund_p
                refund_day = d + timedelta(days=rng.randint(3, 15)) if is_refund else None
                plat = "小程序" if ch == "ch_mini" else rng.choices(["iOS", "Android", "H5", "PC"], [42, 43, 10, 5])[0]
                orders.append(
                    dict(
                        order_id=f"O{oid:08d}",
                        user_id=u["user_id"],
                        order_date=d,
                        channel_code=ch,
                        product_id=p[0],
                        category=cat,
                        quantity=qty,
                        gmv=gmv,
                        discount_amount=discount,
                        pay_amount=pay,
                        refund_day=refund_day,
                        refund_amount=pay if is_refund else 0.0,
                        city=u["city"],
                        platform=plat,
                    )
                )
                order_users.add(u["user_id"])
                oid += 1
            ou = len(order_users)
            cr = conv_rate(ch, d) * rng.uniform(0.92, 1.08)
            uv = int(ou / cr) if ou else int(lam / conv_rate(ch, d))
            traffic.append(
                dict(
                    stat_date=d,
                    channel_code=ch,
                    uv=uv,
                    pv=int(uv * rng.uniform(3.2, 4.8)),
                    add_cart_users=int(max(ou, uv * rng.uniform(0.08, 0.12))),
                    order_users=ou,
                )
            )
        d += timedelta(days=1)
    return orders, traffic


def month_range(start: date, end: date):
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        yield f"{y:04d}-{m:02d}"
        m += 1
        if m == 13:
            y, m = y + 1, 1


def build_targets(rng: random.Random, orders):
    """目标 = 按「无异常」假设推算的月度预期 × 随机 0.96~1.03（正常月份达成率在 100% 上下浮动）。

    故事 1 的缺口正是因为 2026-09 目标没预见到直播流量下滑。
    """
    actual: dict[tuple[str, str], list[float]] = {}
    for o in orders:
        if o["channel_code"] == "ch_live" and (o["order_date"].year, o["order_date"].month) == (2026, 9):
            w = 1 / 0.65  # 还原「无异常」预期
        else:
            w = 1.0
        key = (o["order_date"].strftime("%Y-%m"), CH[o["channel_code"]][2])
        acc = actual.setdefault(key, [0.0, 0.0])
        acc[0] += o["pay_amount"] * w
        acc[1] += w
    rows = []
    for month in month_range(START, date(2026, 12, 1)):
        for grp in ("自营", "付费投放", "内容电商"):
            gmv, cnt = actual.get((month, grp), (0.0, 0.0))
            if gmv == 0:  # 未来月份：按近 3 个月均值外推
                prev = [actual.get((m, grp), (0, 0)) for m in ("2026-08", "2026-09", "2026-10")]
                gmv = sum(p[0] for p in prev) / 3
                cnt = sum(p[1] for p in prev) / 3
            elif month == "2026-11":  # 当月未过完：按整月外推
                gmv, cnt = gmv * 30 / 9, cnt * 30 / 9
            f = rng.uniform(0.96, 1.03)
            rows.append(dict(month=month, channel_group=grp, gmv_target=round(gmv * f, -2), order_target=int(cnt * f)))
    return rows


def write_csv(path: Path, header: list[str], rows) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent.parent / "data" / "demo.duckdb"))
    ap.add_argument("--force", action="store_true", help="目标文件存在时覆盖")
    args = ap.parse_args()

    out = Path(args.out)
    if out.exists():
        if not args.force:
            raise SystemExit(f"{out} 已存在；加 --force 覆盖")
        out.unlink()
    out.parent.mkdir(parents=True, exist_ok=True)

    rng = random.Random(SEED)
    products, users = build_dims(rng)
    orders, traffic = build_orders(rng, products, users)
    targets = build_targets(rng, orders)

    order_cols = [
        "dt", "order_id", "user_id", "order_date", "channel_code", "product_id", "category",
        "quantity", "gmv", "discount_amount", "pay_amount", "is_refund", "refund_amount", "city", "platform",
    ]
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        ord_rows, user_rows, ch_rows, prod_rows, tgt_rows, trf_rows = [], [], [], [], [], []
        for snap in SNAPSHOTS:
            dt = snap.isoformat()
            for o in orders:
                if o["order_date"] > snap:
                    continue
                refunded = o["refund_day"] is not None and o["refund_day"] <= snap
                ord_rows.append([
                    dt, o["order_id"], o["user_id"], o["order_date"].isoformat(), o["channel_code"],
                    o["product_id"], o["category"], o["quantity"], o["gmv"], o["discount_amount"],
                    o["pay_amount"], 1 if refunded else 0, o["refund_amount"] if refunded else 0.0,
                    o["city"], o["platform"],
                ])
            for u in users:
                if u["register_date"] <= snap:
                    user_rows.append([
                        dt, u["user_id"], u["register_date"].isoformat(), u["gender"], u["age_band"],
                        u["city_tier"], u["member_level"], u["first_channel_code"],
                    ])
            ch_rows += [[dt, c[0], c[1], c[2]] for c in CHANNELS]
            prod_rows += [[dt, *p] for p in products]
            tgt_rows += [[dt, r["month"], r["channel_group"], r["gmv_target"], r["order_target"]] for r in targets]
            trf_rows += [
                [dt, r["stat_date"].isoformat(), r["channel_code"], r["uv"], r["pv"], r["add_cart_users"], r["order_users"]]
                for r in traffic if r["stat_date"] <= snap
            ]

        specs = {
            "dwd_order_detail": (order_cols, ord_rows, {
                "dt": "VARCHAR", "order_id": "VARCHAR", "user_id": "VARCHAR", "order_date": "DATE",
                "channel_code": "VARCHAR", "product_id": "VARCHAR", "category": "VARCHAR",
                "quantity": "INTEGER", "gmv": "DECIMAL(18,2)", "discount_amount": "DECIMAL(18,2)",
                "pay_amount": "DECIMAL(18,2)", "is_refund": "INTEGER", "refund_amount": "DECIMAL(18,2)",
                "city": "VARCHAR", "platform": "VARCHAR"}),
            "dim_user": (
                ["dt", "user_id", "register_date", "gender", "age_band", "city_tier", "member_level", "first_channel_code"],
                user_rows,
                {"dt": "VARCHAR", "user_id": "VARCHAR", "register_date": "DATE", "gender": "VARCHAR",
                 "age_band": "VARCHAR", "city_tier": "VARCHAR", "member_level": "VARCHAR",
                 "first_channel_code": "VARCHAR"}),
            "dim_channel": (
                ["dt", "channel_code", "channel_name", "channel_group"], ch_rows,
                {"dt": "VARCHAR", "channel_code": "VARCHAR", "channel_name": "VARCHAR", "channel_group": "VARCHAR"}),
            "dim_product": (
                ["dt", "product_id", "product_name", "category", "brand", "list_price"], prod_rows,
                {"dt": "VARCHAR", "product_id": "VARCHAR", "product_name": "VARCHAR", "category": "VARCHAR",
                 "brand": "VARCHAR", "list_price": "DECIMAL(18,2)"}),
            "ads_sales_target": (
                ["dt", "month", "channel_group", "gmv_target", "order_target"], tgt_rows,
                {"dt": "VARCHAR", "month": "VARCHAR", "channel_group": "VARCHAR",
                 "gmv_target": "DECIMAL(18,2)", "order_target": "INTEGER"}),
            "ads_traffic_daily": (
                ["dt", "stat_date", "channel_code", "uv", "pv", "add_cart_users", "order_users"], trf_rows,
                {"dt": "VARCHAR", "stat_date": "DATE", "channel_code": "VARCHAR", "uv": "INTEGER",
                 "pv": "INTEGER", "add_cart_users": "INTEGER", "order_users": "INTEGER"}),
        }

        con = duckdb.connect(str(out))
        try:
            for name, (header, rows, types) in specs.items():
                p = t / f"{name}.csv"
                write_csv(p, header, rows)
                cols = ", ".join(f"'{k}': '{v}'" for k, v in types.items())
                con.execute(
                    f"CREATE TABLE {name} AS SELECT * FROM read_csv('{p.as_posix()}', header=true, columns={{{cols}}})"
                )
                n = con.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
                print(f"  {name:<20} {n:>8} 行")
        finally:
            con.close()

    latest = SNAPSHOTS[-1].isoformat()
    print(f"[ok] {out}  快照 dt = {', '.join(s.isoformat() for s in SNAPSHOTS)}（最新 {latest}）")
    print(f"     最新快照订单数 = {sum(1 for o in orders if o['order_date'] <= SNAPSHOTS[-1])}")


if __name__ == "__main__":
    main()
