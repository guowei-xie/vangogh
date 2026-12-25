import client from './client'

export type Granularity = 'day' | 'week'

/**
 * 视角（lens）不是「筛选来源」——它是三种不同的业务对象：client 的实体是人，
 * data_app 的实体是应用 / API Key，flywheel 根本不读审计表。各自有各自的指标名
 * 与维度，不能互相套用。
 *
 * 各视角能接受的筛选也因此不同。传了不属于本视角的参数，后端会 400 而不是静默
 * 忽略——时间窗是所有视角共有的，其余各自声明。
 */
export interface WindowQuery {
  from?: string
  to?: string
  granularity?: Granularity
}

export type ClientQuery = WindowQuery & { role_code?: string }
export type DataAppQuery = WindowQuery & { app_code?: string }
export type FlywheelQuery = WindowQuery

/** 口径提示，由后端下发——埋点生效时间是后端的事实，前端不抄第二份。 */
export interface Note {
  level: 'info' | 'warn'
  text: string
}

export interface RespMeta {
  notes: Note[]
  /** 补零之前判定的「窗口内到底有没有数据」，用于区分空态与一条全零线 */
  has_data: Record<string, boolean>
}

interface WithMeta {
  meta: RespMeta
}

// ----------------------------------------------------------- 分析师客户端

export interface ClientOverviewPoint {
  bucket: string
  calls: number
  ok_calls: number
  active_analysts: number
  avg_latency_ms: number | null
  max_latency_ms: number | null
  slow_calls: number
  rows_returned: number
}

export interface ClientSummary {
  calls: number
  ok_calls: number
  ok_rate: number | null
  /** 无角色上下文的调用：会话启动类工具的请求体里没有 role_code 字段，
   *  埋点也就没得填。角色包页的合计因此天然比总调用少这一截。 */
  unattributed_calls: number
  active_analysts: number
  calls_per_analyst: number | null
  avg_latency_ms: number | null
  max_latency_ms: number | null
  slow_calls: number
  rows_returned: number
}

export interface ClientOverviewResp extends WithMeta {
  series: ClientOverviewPoint[]
  summary: ClientSummary
  compare: {
    previous: ClientSummary
    calls_delta_pct: number | null
    active_analysts_delta_pct: number | null
  }
  window: { from: string; to: string }
}

export interface ToolRankItem {
  tool: string
  calls: number
  ok_calls: number
  ok_rate: number | null
  avg_latency_ms: number | null
  share: number | null
}

export interface ClientToolsResp extends WithMeta {
  ranking: ToolRankItem[]
  lanes: string[]
  series: Array<Record<string, string | number>>
}

export interface RoleRankItem {
  role_code: string
  role_name: string | null
  calls: number
  ok_calls: number
  ok_rate: number | null
  active_analysts: number
  authorized_analysts: number
  avg_latency_ms: number | null
}

export interface ClientRolePacksResp extends WithMeta {
  ranking: RoleRankItem[]
  lanes: string[]
  calls_series: Array<Record<string, string | number>>
  active_analysts_series: Array<Record<string, string | number>>
  releases: Array<{ role_code: string; version: string; released_at: string | null }>
}

export interface AnalystPoint {
  bucket: string
  active_analysts: number
  new_analysts: number
  calls: number
  calls_per_analyst: number | null
}

export interface TopAnalyst {
  token_hash: string | null
  token_hash_prefix: string | null
  user_label: string
  calls: number
  ok_rate: number | null
  last_active_at: string | null
  /** 首次通过网关鉴权的时间（tokens.first_used_at），不是首次取数 */
  first_seen_at: string | null
  roles: string[]
}

export interface IdleToken {
  user_label: string
  token_hash_prefix: string
  expires_at: string | null
  last_used_at: string | null
  idle_days: number | null
}

export interface ClientAnalystsResp extends WithMeta {
  series: AnalystPoint[]
  top: TopAnalyst[]
  idle: IdleToken[]
  retention: Array<{
    week: string
    active_analysts: number
    retained_users: number | null
    retention_rate: number | null
  }>
}

export interface ConsumptionResp extends WithMeta {
  table_hotness: Array<{ table_name: string; calls: number; ok_calls: number }>
  template_usage: Array<{
    template_code: string
    calls: number
    ok_calls: number
    avg_latency_ms: number | null
  }>
  errors: Array<{ err_code: string; count: number; affected_users: number }>
}

// ----------------------------------------------------------- 对外数据应用

export interface DataAppPoint {
  bucket: string
  calls: number
  /** 真正用掉业务库资源的那两个接口 */
  query_calls: number
  /** 元数据接口。埋点晚于取数接口，启用日之前恒为 0 */
  meta_calls: number
  ok_calls: number
  active_apps: number
  /** 不是「人」：一把 Key 背后可能是定时任务，也可能是多个消费方 */
  active_api_keys: number
  avg_latency_ms: number | null
  slow_calls: number
  rows_returned: number
}

export interface DataAppSummary {
  calls: number
  query_calls: number
  meta_calls: number
  ok_calls: number
  ok_rate: number | null
  active_apps: number
  active_api_keys: number
  calls_per_app: number | null
  avg_latency_ms: number | null
  max_latency_ms: number | null
  slow_calls: number
  rows_returned: number
}

export interface AppRankItem {
  app_id: number
  app_code: string
  app_name: string | null
  calls: number
  query_calls: number
  ok_calls: number
  ok_rate: number | null
  share: number
  active_api_keys: number
  avg_latency_ms: number | null
  rows_returned: number
  last_called_at: string | null
}

export interface DataAppOverviewResp extends WithMeta {
  series: DataAppPoint[]
  summary: DataAppSummary
  ranking: AppRankItem[]
  window: { from: string; to: string }
}

export interface DataAppEndpointsResp extends WithMeta {
  ranking: Array<{
    tool: string
    kind: 'query' | 'meta'
    calls: number
    ok_rate: number | null
    share: number
    avg_latency_ms: number | null
    rows_returned: number
  }>
}

// ----------------------------------------------------------- 内容与飞轮

export interface FlywheelResp extends WithMeta {
  funnel: {
    stages: Array<{ stage: string; count: number }>
    merged: number
    rejected_proposals: number
    accept_rate: number | null
    merge_rate: number | null
    avg_merge_hours: number | null
  }
  window: { from: string; to: string }
}

export interface PulseResp {
  hours: number
  calls: number
  ok_calls: number
  failed_calls: number
  window: { from: string; to: string }
}

export const analyticsApi = {
  /**
   * 全链路调用总量，工作台的容量参考卡用。唯一跨来源合计的口径，且只合计
   * 「调用次数」——「活跃」类指标不合并，把人和 API Key 加在一起没有意义。
   */
  pulse: (hours = 24) =>
    client.get<PulseResp>('/analytics/pulse', { params: { hours } }).then((r) => r.data),

  client: {
    overview: (q: ClientQuery) =>
      client
        .get<ClientOverviewResp>('/analytics/client/overview', { params: q })
        .then((r) => r.data),
    tools: (q: ClientQuery) =>
      client.get<ClientToolsResp>('/analytics/client/tools', { params: q }).then((r) => r.data),
    rolePacks: (q: ClientQuery) =>
      client
        .get<ClientRolePacksResp>('/analytics/client/role-packs', { params: q })
        .then((r) => r.data),
    analysts: (q: ClientQuery) =>
      client
        .get<ClientAnalystsResp>('/analytics/client/analysts', { params: q })
        .then((r) => r.data),
    content: (q: ClientQuery) =>
      client.get<ConsumptionResp>('/analytics/client/content', { params: q }).then((r) => r.data),
  },

  dataApps: {
    overview: (q: DataAppQuery) =>
      client
        .get<DataAppOverviewResp>('/analytics/data-apps/overview', { params: q })
        .then((r) => r.data),
    endpoints: (q: DataAppQuery) =>
      client
        .get<DataAppEndpointsResp>('/analytics/data-apps/endpoints', { params: q })
        .then((r) => r.data),
    content: (q: DataAppQuery) =>
      client.get<ConsumptionResp>('/analytics/data-apps/content', { params: q }).then((r) => r.data),
  },

  flywheel: (q: FlywheelQuery) =>
    client.get<FlywheelResp>('/analytics/flywheel', { params: q }).then((r) => r.data),
}
