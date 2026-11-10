// 状态枚举集中映射：见 PRD §5.5.2 与 docs/优化路线图.md 附录 A
// kind 区分语义不同的状态体系，避免角色包"released" 与内容资产"active" 混用

export type StatusKind =
  | 'asset'
  | 'role_pack_version'
  | 'token'
  | 'feedback'
  | 'feedback_material'
  | 'table'
  | 'system_agent'
  | 'content_pr'
  | 'change_proposal'
  | 'revision_source'
  | 'data_app'
  | 'data_app_key'
  | 'data_source_table'
  | 'bulk_outcome'

export type ElTagType = 'primary' | 'success' | 'warning' | 'info' | 'danger'

/** 业务语义色板：与 styles/tokens.css 的 ht-status-pill--* 对应。 */
export type StatusTone = 'success' | 'warning' | 'danger' | 'info' | 'primary'

export interface StatusMeta {
  text: string
  type: ElTagType
  tone: StatusTone
  tip?: string
}

const ASSET: Record<string, StatusMeta> = {
  enabled: { text: '启用', type: 'success', tone: 'success', tip: '可被新角色包引用' },
  disabled: { text: '停用', type: 'info', tone: 'info', tip: '不可被新角色包引用，旧版本继续生效' },
}

const ROLE_PACK_VERSION: Record<string, StatusMeta> = {
  draft: { text: '草稿', type: 'info', tone: 'info', tip: '未对外发布' },
  released: { text: '已发布', type: 'success', tone: 'success', tip: '当前 role_pack 对外服务的版本' },
}

const TOKEN: Record<string, StatusMeta> = {
  active: { text: '生效中', type: 'success', tone: 'success' },
  revoked: { text: '已吊销', type: 'danger', tone: 'danger' },
  expired: { text: '已过期', type: 'warning', tone: 'warning' },
}

const FEEDBACK: Record<string, StatusMeta> = {
  new: { text: '待处理', type: 'danger', tone: 'warning', tip: '等待运营复核；可能是新上报，也可能是退回重审' },
  accepted: { text: '已采纳', type: 'success', tone: 'success', tip: '已沉淀为素材供 Agent 生成提案；可退回重审' },
  rejected: { text: '已忽略', type: 'info', tone: 'info', tip: '未进入素材池；可退回重审' },
}

const FEEDBACK_MATERIAL: Record<string, StatusMeta> = {
  available: { text: '待消费', type: 'success', tone: 'success', tip: '默认会被 Agent 拉取' },
  consumed: { text: '已消费', type: 'warning', tone: 'warning', tip: '已有提案使用过，仍可继续拉取' },
  archived: { text: '已归档', type: 'info', tone: 'info', tip: '默认不再被 Agent 拉取；可能因来源反馈退回被自动归档，原因见归档信息' },
}

const TABLE: Record<string, StatusMeta> = {
  draft: { text: '草稿', type: 'info', tone: 'info' },
  published: { text: '已发布', type: 'success', tone: 'success' },
}

const SYSTEM_AGENT: Record<string, StatusMeta> = {
  draft: { text: '草稿', type: 'info', tone: 'info' },
  active: { text: '已生效', type: 'success', tone: 'success' },
}

const CONTENT_PR: Record<string, StatusMeta> = {
  draft: { text: '待复核', type: 'warning', tone: 'warning' },
  merged: { text: '已合入', type: 'success', tone: 'success' },
  rejected: { text: '已拒绝', type: 'info', tone: 'info' },
}

const CHANGE_PROPOSAL: Record<string, StatusMeta> = {
  draft: { text: '草稿', type: 'info', tone: 'info', tip: '尚未写回资产，需运营或 agent 复核' },
  proposed: { text: '待复核', type: 'warning', tone: 'warning', tip: '已有 agent/人工编辑，等待运营审核' },
  merged: { text: '已合入', type: 'success', tone: 'success', tip: '已写回资产' },
  rejected: { text: '已拒绝', type: 'info', tone: 'danger', tip: '已被拒绝' },
}

const REVISION_SOURCE: Record<string, StatusMeta> = {
  candidate: { text: '原稿', type: 'info', tone: 'info', tip: '来自客户端反馈，不可直接合并' },
  agent: { text: 'Agent 提案', type: 'primary', tone: 'primary', tip: '本地 agent 推送' },
  human: { text: '人工编辑', type: 'success', tone: 'success', tip: '运营在后台手编' },
}

/** 列表批量操作的逐条结果 */
const BULK_OUTCOME: Record<string, StatusMeta> = {
  ok: { text: '成功', type: 'success', tone: 'success' },
  failed: { text: '失败', type: 'danger', tone: 'danger' },
  skipped: { text: '跳过', type: 'info', tone: 'info' },
}

const DATA_APP: Record<string, StatusMeta> = {
  active: { text: '生效中', type: 'success', tone: 'success', tip: '可正常调用 /api/v1 取数' },
  disabled: { text: '已停用', type: 'danger', tone: 'danger', tip: '所有 key 暂时不可用，可恢复' },
  archived: { text: '已归档', type: 'info', tone: 'info', tip: '长期下线，列表默认隐藏' },
}

const DATA_APP_KEY: Record<string, StatusMeta> = {
  active: { text: '生效中', type: 'success', tone: 'success' },
  revoked: { text: '已吊销', type: 'danger', tone: 'danger' },
}

// 远程数据源详情页的"远端表 vs 本地表元数据"对比状态
const DATA_SOURCE_TABLE: Record<string, StatusMeta> = {
  new: { text: '未同步', type: 'primary', tone: 'primary', tip: '远端可查但尚未登记进表元数据，勾选后同步' },
  synced: { text: '已同步', type: 'success', tone: 'success', tip: '本地列结构与远端一致' },
  drifted: { text: '有漂移', type: 'warning', tone: 'warning', tip: '远端列结构已变化（如新增成本列），需重新同步，否则模板列白名单缺新列' },
  conflict: { text: '冲突', type: 'danger', tone: 'danger', tip: '与其他来源的同名表冲突，不可接入（一张表只能属于一个来源）' },
  not_ready: { text: '未就绪', type: 'info', tone: 'info', tip: '远端已开放但底表尚未建成（如远端新表要等下一次整跑），稍后再同步' },
  archived: { text: '已下线', type: 'info', tone: 'info', tip: '本地已下线，不再同步；要用先在「表元数据 → 归档」恢复' },
}

const KIND_TABLE: Record<StatusKind, Record<string, StatusMeta>> = {
  asset: ASSET,
  role_pack_version: ROLE_PACK_VERSION,
  token: TOKEN,
  feedback: FEEDBACK,
  feedback_material: FEEDBACK_MATERIAL,
  table: TABLE,
  system_agent: SYSTEM_AGENT,
  content_pr: CONTENT_PR,
  change_proposal: CHANGE_PROPOSAL,
  revision_source: REVISION_SOURCE,
  data_app: DATA_APP,
  data_app_key: DATA_APP_KEY,
  data_source_table: DATA_SOURCE_TABLE,
  bulk_outcome: BULK_OUTCOME,
}

export function statusMeta(kind: StatusKind, status: string | null | undefined): StatusMeta {
  if (!status) return { text: '-', type: 'info', tone: 'info' }
  return KIND_TABLE[kind]?.[status] ?? { text: status, type: 'info', tone: 'info' }
}

const CATEGORY: Record<string, string> = {
  metric: '指标口径',
  sql_template: 'SQL 模板',
  method: '方法论',
  table_doc: '表元数据',
  system_prompt: '系统提示词',
  workflow: '工作流',
  role_pack_version: '角色包版本',
  preference: '个人偏好',
}

export function categoryLabel(category: string | null | undefined): string {
  if (!category) return '-'
  return CATEGORY[category] ?? category
}

const STALE_REASON: Record<string, string> = {
  content_changed: '内容已变更',
  disabled: '资产已停用',
  deleted: '资产已删除',
  missing_snapshot: '缺少快照',
}

export function staleLabel(reason: string | null | undefined): string {
  if (!reason) return '过时'
  return STALE_REASON[reason] ?? reason
}
