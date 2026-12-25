// 后端错误码 → 用户可读中文映射。
// 与 src/vangogh/common/errors.py、各 admin/routes 抛出的 VangoghError code 对齐。
// 新增错误码时同步本表。

export const ERROR_MESSAGES: Record<string, string> = {
  // 鉴权 / 限流（gateway 主要使用，admin 也会透传）
  TOKEN_INVALID: '凭证已失效，请重新登录',
  TOKEN_REVOKED: 'token 已被吊销',
  TOKEN_NOT_FOUND: 'token 不存在',
  TOKEN_EXPIRED: 'token 已过期',
  ROLE_NOT_GRANTED: '当前 token 未授权该角色',
  FORBIDDEN_TABLE: '该表不在角色可见范围',
  FORBIDDEN_COLUMN: '该列已被显式禁查',
  RATE_LIMITED: '请求过于频繁，请稍后再试',

  // SQL 防御
  SQL_PARSE_FAILED: 'SQL 解析失败，请检查语法',
  FORBIDDEN_STMT: '仅允许 SELECT / WITH 查询',
  FORBIDDEN_FUNC: '该 SQL 使用了禁用函数',
  QUERY_TIMEOUT: '业务库查询超时',
  ROLE_CONFIG_INCOMPLETE: '角色包或表元数据配置不完整，请补登表结构或调整权限',
  RESULT_TOO_LARGE: '查询结果过大，请收窄范围',
  PLATFORM_CONFIG_ERROR: '平台配置错误',

  // 角色包
  ROLE_PACK_NOT_FOUND: '角色包不存在',
  ROLE_PACK_EXISTS: '角色包代码已存在',
  VERSION_NOT_FOUND: '角色包版本不存在',
  STATUS_LOCKED: '当前状态不允许该操作',
  ASSET_NOT_FOUND: '所选资产不存在或未生效，请检查内容仓库',
  TEMPLATE_NOT_FOUND: 'SQL 模板不存在或未授权',

  // 内容仓库
  METRIC_NOT_FOUND: '指标不存在',
  METRIC_EXISTS: '指标 code:version 已存在',
  METHOD_NOT_FOUND: '方法论不存在',
  METHOD_EXISTS: '方法论 code:version 已存在',
  TPL_NOT_FOUND: 'SQL 模板不存在',
  TPL_EXISTS: 'SQL 模板 code:version 已存在',
  STATUS_FORBIDDEN: '当前状态不允许此操作',

  // 表元数据
  TABLE_NOT_FOUND: '表元数据不存在',
  BAD_SENSITIVITY: '非法的 sensitivity 值',
  OWNER_REQUIRED: '发布前必须指定 owner',
  NO_TABLES: '尚未配置 table_acl，无法生成三件套',

  // 反馈
  FEEDBACK_NOT_FOUND: '反馈不存在',
  FEEDBACK_EMPTY: '候选变更为空',
  FEEDBACK_TOO_MANY: '单批候选不能超过 5 条',
  FEEDBACK_BAD_CATEGORY: '候选 category 不合法',
  FEEDBACK_DUP_ID: '候选 id 重复',
  FEEDBACK_PREFERENCE_LEAKED: '候选不应包含 preference 类型',
  FEEDBACK_BAD_SHAPE: '候选字段缺失或格式错误',
  FEEDBACK_BATCH_CONFLICT: '该批次号已提交过不同内容，请换一个批次号',
  FM_NOT_FOUND: '反馈素材不存在',
  FM_BAD_STATUS: '素材状态不合法',
  FM_ARCHIVED: '已归档素材不可创建提案',

  // SystemAgent
  SYSTEM_AGENT_NOT_FOUND: '全局 Agent 不存在',

  // 远程数据源（config.ini [data_source.*]）
  DATA_SOURCE_UNAVAILABLE: '远程数据源不可用（未配置/未启用/不可达）',
  DATA_SOURCE_AUTH_FAILED: '远程数据源拒绝了本平台凭证，请联系管理员重签 key',
  DATA_NOT_READY: '远程数据源的数据尚未就绪，请稍后重试',
  REMOTE_QUERY_REJECTED: '远端数据源拒绝执行该查询（远端白名单更窄）',
  CROSS_SOURCE_JOIN: 'SQL 同时引用了多个数据源的表，请拆成两次查询',

  // 通用
  VALIDATION_ERROR: '请求参数校验失败',
  INTERNAL_ERROR: '服务器内部错误',
}

export function humanizeError(code: string | undefined, fallback: string): string {
  if (!code) return fallback
  return ERROR_MESSAGES[code] ?? fallback
}

export interface BackendErrorBody {
  code?: string
  message?: string
  details?: Record<string, unknown>
}

/**
 * 展开 VALIDATION_ERROR 的 details（FastAPI RequestValidationError 经
 * 服务端统一异常处理器后会带 details.errors: [{loc, msg, type}, ...]）。
 * 取前两条字段定位拼成可读文案；多于两条则补 "等 N 项"。
 */
function formatValidationDetails(details: unknown): string | null {
  if (!details || typeof details !== 'object') return null
  const errs = (details as { errors?: unknown }).errors
  if (!Array.isArray(errs) || errs.length === 0) return null
  const parts: string[] = []
  for (const e of errs.slice(0, 2)) {
    if (typeof e !== 'object' || e === null) continue
    const loc = (e as { loc?: unknown }).loc
    const msg = (e as { msg?: unknown }).msg
    const field = Array.isArray(loc) ? loc.filter((s) => s !== 'body').join('.') : ''
    parts.push(field ? `${field}: ${msg}` : String(msg))
  }
  if (errs.length > 2) parts.push(`等 ${errs.length} 项`)
  return parts.join('；')
}

/**
 * SCOPE_DENIED（角色运营越出绑定角色包）：服务端 details.hint 已是给人看的处置说明，
 * 直接用它；表范围超限（reason=acl_expand）再补上具体超出了哪些表 / 列。
 */
function describeScopeDenied(err: BackendErrorBody, fallback: string): string {
  const d = (err.details ?? {}) as {
    hint?: string
    added_tables?: string[]
    opened_columns?: Record<string, string[]>
    changed_row_filters?: string[]
  }
  const parts: string[] = []
  if (d.added_tables?.length) parts.push(`新增表：${d.added_tables.join('、')}`)
  const opened = Object.entries(d.opened_columns ?? {})
  if (opened.length) {
    parts.push(`放开禁查列：${opened.map(([t, cols]) => `${t}（${cols.join('、')}）`).join('；')}`)
  }
  if (d.changed_row_filters?.length) parts.push(`改了行过滤：${d.changed_row_filters.join('、')}`)
  const base = d.hint ?? err.message ?? fallback
  return parts.length ? `${base}。${parts.join('；')}` : base
}

/** 错误体 → 人话；VALIDATION_ERROR 附上字段定位。拦截器 toast 与调用方自行展示共用这一口径。 */
export function describeBackendError(err: BackendErrorBody, fallback: string): string {
  if (err.code === 'SCOPE_DENIED') return describeScopeDenied(err, fallback)
  const friendly = humanizeError(err.code, err.message ?? fallback)
  const detail = err.code === 'VALIDATION_ERROR' ? formatValidationDetails(err.details) : null
  return detail ? `${friendly}（${detail}）` : friendly
}

/** 从 axios 异常里解出后端错误体（{error:{code,message}} 契约的唯一前端解构点）。 */
export function extractBackendError(e: unknown): BackendErrorBody {
  return (
    (e as { response?: { data?: { error?: BackendErrorBody } } })?.response?.data?.error ??
    {}
  )
}

/** 组合快捷方式：解出错误体并转成人话（无 code 时用 message 原文，再兜 fallback）。 */
export function humanizeAxiosError(e: unknown, fallback: string): string {
  return describeBackendError(extractBackendError(e), fallback)
}
