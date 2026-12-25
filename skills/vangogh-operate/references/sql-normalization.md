# SQL 规范化（落库前必看）

从外部资料（hive SQL、mysql 业务库脚本、岗位 SOP 中嵌的 SQL）萃取 `metric.sql` / `sql_template.sql` / `table_doc.sql_examples` 等字段时，**不允许把原始 SQL 原样落库**，必须先做下面的规范化再写进 payload。

适用场景：

- `target_kind=sql_template` 的 `payload.sql`
- `target_kind=metric` 的 `payload.sql` / `payload.calc_sql`
- `target_kind=table_doc` / `workflow` / `method` / `system_prompt` 中的示例 SQL 片段
- 任何会被客户端直接喂给业务库执行的 SQL 字符串

## 0. 先确认目标方言

平台的**本地业务库**由部署方在 `[business_db] engine` 中选择，是 **DuckDB**（默认）或 **MySQL 8.0**，两者写法不通用。改写前先跑一次：

```bash
inventory query --sql 'SELECT version() AS v' --limit 1
```

- 返回以 `v` 开头的版本号（如 `v1.4.1`）→ DuckDB，按第 3 节改写；
- 返回 `8.0.36` 这类版本号 → MySQL，按第 4 节改写。

远程数据源的表（`inventory list table_doc` 可看来源）按**该数据源自己的方言**写，默认是 DuckDB 方言。一条 SQL 不能同时引用本地表和远程表。

## 1. 去掉 `src_db.` 库名前缀

外部脚本里常见的形如 `src_db.xxxx_table` 的引用，落库前必须去掉库名前缀，只保留表名：

```sql
-- 原文（hive）
SELECT * FROM src_db.dim_user WHERE dt = '2026-05-22'
-- 规范化
SELECT * FROM dim_user WHERE dt = '2026-05-22'
```

> 保留前缀会报库或 schema 不存在；MySQL 引擎下网关会直接拒绝带库名前缀的表名。

## 2. 外部表名 → 平台表名映射

外部业务库的表名可能与平台登记的表名不一致。已知映射如下（示例，按你的环境维护；**不在表里的不要乱猜**）：

| 外部表名（原文） | 平台表名（落库后） |
|---|---|
| `ods_sales_target` | `ads_sales_target` |
| `ods_order_detail` | `dwd_order_detail` |

> 表里没收录的，先 `inventory list table_doc --search <表名关键词>` 看平台是否已有对应表元数据；找不到时**停下来询问用户对应的平台表名**，不要照原文落库。

## 3. 改写为 DuckDB

| 场景 | mysql / hive 写法 | DuckDB 写法 |
|---|---|---|
| 日期相加 | `DATE_ADD(d, INTERVAL 1 DAY)` | `d + INTERVAL 1 DAY` |
| 日期格式化 | `DATE_FORMAT(d, '%Y-%m-%d')` | `strftime(d, '%Y-%m-%d')` |
| 当前日期 | `CURDATE()` | `CURRENT_DATE` |
| 字符串拼接 | `CONCAT(a, b)` | `CONCAT(a, b)` 或 `a \|\| b` |
| 空值兜底 | `IFNULL(x, 0)` / `NVL(x, 0)` | `COALESCE(x, 0)` |
| 标识符引号 | `` `col_name` `` | `"col_name"` |
| 分页 | `LIMIT m, n` | `LIMIT n OFFSET m` |
| 正则匹配 | `RLIKE` / `REGEXP` | `regexp_matches(col, 'pattern')` |
| 数组展开 | `LATERAL VIEW explode(arr)` | `unnest(arr)` 或 `CROSS JOIN UNNEST(arr)` |

## 4. 改写为 MySQL 8.0

| 场景 | 不可用的写法（hive / DuckDB） | MySQL 写法 |
|---|---|---|
| 日期格式化 | `strftime(d, '%Y%m%d')` / `date_format(d,'yyyyMMdd')` | `DATE_FORMAT(d, '%Y%m%d')` |
| 截断到月 | `date_trunc('month', d)` | `DATE(DATE_FORMAT(d, '%Y-%m-01'))` |
| 日期差 | `date_diff('day', a, b)` | `DATEDIFF(b, a)` / `TIMESTAMPDIFF(MONTH, a, b)` |
| 类型转换 | `x::INT`、`try_cast(x AS INT)` | `CAST(x AS SIGNED)` / `CAST(x AS DECIMAL(20,4))` |
| 正则匹配 | `regexp_matches(col, 'p')`、`RLIKE` | `col REGEXP 'p'` 或 `REGEXP_LIKE(col, 'p')` |
| 条件聚合 | `count(*) FILTER (WHERE c)` | `SUM(CASE WHEN c THEN 1 ELSE 0 END)` |
| 分组全部列 | `GROUP BY ALL` | 显式写出全部非聚合列 |
| 排除列 | `SELECT * EXCLUDE (a)` | 显式列清单 |
| 标识符与别名引号 | `"col_name"`、`AS "渠道"` | 反引号：`` `col_name` ``、`` AS `渠道` ``。**双引号在 MySQL 里是字符串**，`"col"` 会变成常量、结果全错，网关会拒绝 |
| 分位数 / 中位数 | `quantile_cont(x, 0.5)` / `median(x)` | 无内置；用 `ROW_NUMBER()` + `COUNT(*) OVER()` 取中位行 |
| 窗口过滤 | `QUALIFY rn = 1` | 外包一层子查询 `WHERE rn = 1` |
| 多维小计 | `GROUPING SETS` / `CUBE` / `ROLLUP(a, b)` | `GROUP BY a, b WITH ROLLUP`；其他组合用 `UNION ALL` |
| 数字序列 | `range(0, n)` / `generate_series(...)` | `WITH RECURSIVE`（默认上限 1000 层） |
| 字符串聚合 | `string_agg(x, ',')` | `GROUP_CONCAT(DISTINCT x ORDER BY x SEPARATOR ',')`。**必须写 `ORDER BY`**，否则拼接顺序不固定，按结果分组会被拆散 |
| 数组展开 | `unnest(arr)` / `LATERAL VIEW explode` | 无数组类型；按业务改写或停下询问 |
| 字符串拼接 | `a \|\| b` | `CONCAT(a, b)`（`\|\|` 默认是逻辑或） |
| 字符串里的反斜杠 | 普通字符（DuckDB） | **是转义符**；模板参数不允许含 `\` |

两张表之外的方言特性，**先停下来在 candidate 的 rationale 字段里标注「需方言适配：<原文片段>」**，让运营在审核时拍板，不要凭印象改写造成口径漂移。

## 5. 检查空值与首尾空白

上游同步未清洗时，文本列里的空值可能是 `'NA'`、`''` 等字符串，`IS NULL` 判不出来；文本值也可能带首尾空格或制表符，导致等值过滤漏行、分组拆散。**先抽样确认是否存在这些现象**，存在时再处理：

| 目的 | 写法 |
|---|---|
| 判空 | `NULLIF(NULLIF(TRIM(col), ''), 'NA') IS NULL` |
| 非空计数 | `COUNT(NULLIF(NULLIF(TRIM(col), ''), 'NA'))` |
| 文本转数值 | `CAST(NULLIF(NULLIF(TRIM(col), ''), 'NA') AS DECIMAL(20,4))`。MySQL 里 `CAST('NA' AS SIGNED)` **静默得 0**，会把空值算成 0 |
| 等值过滤 / 分组 | 两侧统一 `TRIM(col)` |

## 写入前自检 checklist

每条含 SQL 的候选在 `propose new` 之前都要走一遍：

- [ ] 已确认目标方言（第 0 节）
- [ ] 已删除所有库名前缀
- [ ] 已替换表名；未覆盖的表名已与用户确认
- [ ] 函数、标识符引号、LIMIT 等已改成目标方言
- [ ] 已抽样检查空值写法与首尾空白，需要时已处理
- [ ] 已用 `inventory query --sql '<改写后的 SQL>' --limit 5` 在业务库上实跑通过
- [ ] rationale 里注明 "SQL 已按 references/sql-normalization.md 规范化"，便于 reviewer 复核

任意一项未通过就不要 `propose new`——先回到候选清单修订 SQL，再继续。
