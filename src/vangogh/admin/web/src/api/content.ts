import client from './client'

export interface ActiveRefItem {
  role_pack_code: string
  role_pack_name: string
  version: string
  released: boolean
  pinned: boolean
}

export interface ContentListItem {
  id: number
  code: string
  name: string
  enabled: boolean
  active_refs: ActiveRefItem[]
}

export interface ReferenceItem {
  role_pack_code: string
  role_pack_name: string
  version: string
  status: string
}

/** 在 contract 标准键（depends_on_methods / depends_on_metrics）里声明依赖本资产的工作流 */
export interface DependentWorkflow {
  id: number
  code: string
  name: string
  enabled: boolean
}

/** 保存后的弱校验告警：不拦截，随响应下发 */
export interface AssetWarning {
  code: string
  kind?: string
  ref?: string
  workflow?: string
  message: string
}

export interface MetricDetail {
  id: number
  code: string
  name: string
  definition: string
  unit: string | null
  drilldown_dims: string[] | null
  enabled: boolean
  content_hash: string
  references: ReferenceItem[]
  dependent_workflows: DependentWorkflow[]
}

export interface SqlTemplateDetail {
  id: number
  code: string
  name: string
  sql: string
  params_schema: Record<string, unknown>[]
  owner: string | null
  enabled: boolean
  content_hash: string
  references: ReferenceItem[]
}

export interface MethodDetail {
  id: number
  code: string
  name: string
  description: string
  enabled: boolean
  content_hash: string
  references: ReferenceItem[]
  dependent_workflows: DependentWorkflow[]
  script_example: string | null
  script_recommended_deps: string | null
  params_schema: Record<string, unknown>[] | null
}

export interface MetricReq {
  code: string
  name: string
  definition: string
  unit?: string | null
  drilldown_dims?: string[] | null
}

export interface SqlTemplateReq {
  code: string
  name: string
  sql: string
  params_schema?: Record<string, unknown>[]
  owner?: string | null
}

export interface MethodReq {
  code: string
  name: string
  description: string
  script_example?: string | null
  script_recommended_deps?: string | null
  params_schema?: Record<string, unknown>[]
}

export interface MetricPatchReq {
  name?: string
  definition?: string
  unit?: string | null
  drilldown_dims?: string[] | null
}

export interface SqlTemplatePatchReq {
  name?: string
  sql?: string
  params_schema?: Record<string, unknown>[]
  owner?: string | null
}

export interface MethodPatchReq {
  name?: string
  description?: string
  script_example?: string | null
  script_recommended_deps?: string | null
  params_schema?: Record<string, unknown>[] | null
}

export interface SystemPromptDetail {
  id: number
  code: string
  name: string
  content: string
  enabled: boolean
  content_hash: string
  references: ReferenceItem[]
}

export interface SystemPromptReq {
  code: string
  name: string
  content: string
}

export interface SystemPromptPatchReq {
  name?: string
  content?: string
}

export interface WorkflowDetail {
  id: number
  code: string
  name: string
  workflow_md: string
  contract: Record<string, unknown>
  enabled: boolean
  content_hash: string
  references: ReferenceItem[]
}

export interface WorkflowReq {
  code: string
  name: string
  workflow_md: string
  contract?: Record<string, unknown>
}

export interface WorkflowPatchReq {
  name?: string
  workflow_md?: string
  contract?: Record<string, unknown>
}

/** 本页面会话内内容资产的写操作计数：依赖选择器据此判断缓存的方法 / 指标选项是否过期 */
let contentWriteSeq = 0
export const contentWriteSeqNow = () => contentWriteSeq
function bumpWriteSeq<T>(r: T): T {
  contentWriteSeq++
  return r
}

function makeAssetApi<TDetail>(path: string) {
  return {
    list: (opts?: { archived?: boolean }) =>
      client
        .get<ContentListItem[]>(path, {
          params: opts?.archived ? { archived: true } : undefined,
        })
        .then((r) => r.data),
    get: (id: number) =>
      client.get<TDetail>(`${path}/${id}`).then((r) => r.data),
    create: (req: unknown) =>
      client
        .post<{ id: number; warnings: AssetWarning[] }>(path, req)
        .then((r) => bumpWriteSeq(r.data)),
    patch: (id: number, req: unknown) =>
      client
        .patch<{ ok: boolean; warnings: AssetWarning[] }>(`${path}/${id}`, req)
        .then((r) => bumpWriteSeq(r.data)),
    enable: (id: number) =>
      client.post(`${path}/${id}/enable`).then((r) => bumpWriteSeq(r.data)),
    disable: (id: number) =>
      client.post(`${path}/${id}/disable`).then((r) => bumpWriteSeq(r.data)),
  }
}

/** 方法 / 指标额外提供批量反查：{code: 在 contract 里声明依赖它的工作流}（停用确认用） */
function withDependents<TDetail>(path: string) {
  return {
    ...makeAssetApi<TDetail>(path),
    dependents: (codes: string[]) =>
      client
        .get<Record<string, DependentWorkflow[]>>(`${path}/dependents`, {
          params: { codes: codes.join(',') },
        })
        .then((r) => r.data),
  }
}

export const metricsApi = withDependents<MetricDetail>('/metrics')
export const sqlTemplatesApi = makeAssetApi<SqlTemplateDetail>('/sql-templates')
export const methodsApi = withDependents<MethodDetail>('/methods')
export const systemPromptsApi = makeAssetApi<SystemPromptDetail>('/system-prompts')
export const workflowsApi = makeAssetApi<WorkflowDetail>('/workflows')
