# SQL 规范化（落库前必看）

本平台运行时数据源是 **DuckDB**。从外部资料（hive SQL、mysql 业务库脚本、岗位 SOP 中嵌的 SQL）萃取 `metric.sql` / `sql_template.sql` / `table_doc.sql_examples` 等字段时，**不允许把原始 SQL 原样落库**，必须先做下面的规范化再写进 payload。

适用场景：

- `target_kind=sql_template` 的 `payload.sql`
- `target_kind=metric` 的 `payload.sql` / `payload.calc_sql`
- `target_kind=table_doc` / `workflow` / `method` 中的示例 SQL 片段
- 任何会被客户端直接喂给 DuckDB 执行的 SQL 字符串

## 注意事项

### 1. 去掉 `src_db.` 库名前缀（hive → duckdb）

外部 hive 脚本里常见的形如 `src_db.xxxx_table` 的引用，落库前必须去掉 `src_db.` 前缀，只保留表名：

```sql
-- 原文（hive）
SELECT * FROM src_db.dim_user WHERE dt = '2026-05-22'
-- 规范化（duckdb）
SELECT * FROM dim_user WHERE dt = '2026-05-22'
```

> DuckDB 端没有 `src_db` schema；保留库前缀会直接报 `Catalog Error: Schema with name src_db does not exist`。

### 2. mysql 表名 → DuckDB 表名映射

外部 mysql 业务库的表名与当前 vangogh 平台依赖的 DuckDB 表名不一致，引用时需要做表名替换。已知映射如下（**如涉及才替换，不在表里的不要乱猜**）：

| mysql 表名（原文）              | duckdb 表名（落库后）                     |
|--------------------------------|------------------------------------------|
| `ods_sales_target`             | `ads_sales_target`                       |
| `ods_order_detail`             | `dwd_order_detail`                       |

> 表里没收录的 mysql 表，先 `inventory list table_doc --search <表名关键词>` 看平台是否已有对应 DuckDB 表元数据；找不到时**停下来询问用户对应的 duckdb 表名**，不要照原文落库。

### 3. SQL 语法 mysql / hive → DuckDB 兼容化

外部 SQL 可能带 mysql 或 hive 方言特性，最终入库必须改写为 **DuckDB 可兼容语法**。常见差异：

| 场景        | mysql / hive 写法                            | duckdb 等价写法                            |
|------------|---------------------------------------------|-------------------------------------------|
| 日期相加    | `DATE_ADD(d, INTERVAL 1 DAY)` (mysql)        | `d + INTERVAL 1 DAY`                       |
| 日期格式化  | `DATE_FORMAT(d, '%Y-%m-%d')` (mysql)         | `strftime(d, '%Y-%m-%d')`                  |
| 当前日期    | `CURDATE()` (mysql) / `current_date` (hive)  | `CURRENT_DATE`                             |
| 字符串拼接  | `CONCAT(a, b)`                               | `CONCAT(a, b)` 或 `a \|\| b`               |
| 取整        | `IFNULL(x, 0)` (mysql) / `NVL(x,0)` (hive)   | `COALESCE(x, 0)`                           |
| 反引号标识  | `` `col_name` `` (mysql/hive)                | `"col_name"` (DuckDB 用双引号)             |
| `LIMIT m, n` (mysql)                          | —                                            | `LIMIT n OFFSET m`                         |
| `RLIKE` / `REGEXP` (hive/mysql)              | —                                            | `regexp_matches(col, 'pattern')`           |
| LATERAL VIEW explode(arr) (hive)             | —                                            | `unnest(arr)` 或 `CROSS JOIN UNNEST(arr)`  |

不在上表内的方言特性，遇到时**先停下来在 candidate 的 rationale 字段里标注"需 DuckDB 适配：<原文片段>"** 让运营在审核时拍板，不要凭印象改写造成口径漂移。

## 写入前自检 checklist

每条含 SQL 的候选在 `propose new` 之前都要走一遍：

- [ ] 已删除所有 `src_db.` 前缀
- [ ] 已按上表替换 mysql → duckdb 表名；未覆盖的表名已与用户确认
- [ ] 已把方言函数 / 标识符引号 / LIMIT 等改成 DuckDB 兼容形式
- [ ] rationale 里注明 "SQL 已按 references/sql-normalization.md 规范化"，便于 reviewer 复核

任意一项未通过就不要 `propose new`——先回到候选清单修订 SQL，再继续。
