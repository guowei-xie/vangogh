<template>
  <div v-loading="loading">
    <el-card v-if="detail" style="margin-bottom: 12px">
      <div class="head">
        <div>
          <div class="head__title">
            {{ detail.name }}
            <span class="head__code">{{ detail.code }}</span>
            <StatusTag :status="detail.status" kind="data_app" />
          </div>
          <div class="head__desc">{{ detail.description || '（无描述）' }}</div>
        </div>
        <el-button @click="$router.push('/data-apps')">返回列表</el-button>
      </div>
    </el-card>

    <el-tabs v-if="detail" v-model="activeTab">
      <!-- 1. 基本信息 -->
      <el-tab-pane label="基本信息" name="basic">
        <el-card>
          <el-form label-width="150px" style="max-width: 640px">
            <el-form-item label="名称">
              <el-input v-model="basicForm.name" :disabled="!canWrite" />
            </el-form-item>
            <el-form-item label="描述">
              <el-input
                v-model="basicForm.description"
                type="textarea"
                :rows="2"
                :disabled="!canWrite"
              />
            </el-form-item>
            <el-form-item label="状态">
              <el-select v-model="basicForm.status" :disabled="!canWrite" style="width: 200px">
                <el-option label="生效中（active）" value="active" />
                <el-option label="停用（disabled）" value="disabled" />
                <el-option label="归档（archived）" value="archived" />
              </el-select>
              <div class="hint">停用后该应用所有 key 立即不可用（403），可随时恢复。</div>
            </el-form-item>
            <el-form-item label="允许自由 SQL">
              <el-switch v-model="basicForm.allow_free_sql" :disabled="!canWrite" />
              <div class="hint">
                关闭时外部系统只能调模板取数接口；开启后可提交自由 SELECT（仍受只读防护 + 表 ACL + 脱敏约束）。
              </div>
            </el-form-item>
            <el-form-item label="限流 QPS（秒级）">
              <el-input-number
                v-model="basicForm.rate_per_second"
                :min="1"
                :disabled="!canWrite"
                placeholder="留空用全局默认"
              />
              <span class="hint" style="margin-left: 8px">留空 = 用全局默认；应用级共享（多 key 共用限额）</span>
            </el-form-item>
            <el-form-item label="限流（每分钟）">
              <el-input-number
                v-model="basicForm.rate_per_minute"
                :min="1"
                :disabled="!canWrite"
                placeholder="留空用全局默认"
              />
            </el-form-item>
            <el-form-item v-if="canWrite">
              <el-button type="primary" :loading="savingBasic" @click="saveBasic">保存</el-button>
            </el-form-item>
          </el-form>
        </el-card>
      </el-tab-pane>

      <!-- 2. API Keys -->
      <el-tab-pane label="API Keys" name="keys">
        <el-card>
          <div style="margin-bottom: 12px">
            <el-button v-if="canWrite" type="primary" @click="showIssue = true">签发新 Key</el-button>
          </div>
          <el-table :data="detail.keys" stripe>
            <el-table-column prop="key_prefix" label="Key 前缀" width="140">
              <template #default="{ row }"><code>{{ row.key_prefix }}…</code></template>
            </el-table-column>
            <el-table-column prop="name" label="备注" min-width="120">
              <template #default="{ row }">{{ row.name || '—' }}</template>
            </el-table-column>
            <el-table-column label="状态" width="100">
              <template #default="{ row }">
                <StatusTag :status="row.status" kind="data_app_key" />
              </template>
            </el-table-column>
            <el-table-column label="有效期至" min-width="150">
              <template #default="{ row }">
                {{ row.expires_at ? formatDateTime(row.expires_at) : '永久' }}
              </template>
            </el-table-column>
            <el-table-column label="最近使用" min-width="150">
              <template #default="{ row }">
                {{ row.last_used_at ? formatDateTime(row.last_used_at) : '—' }}
              </template>
            </el-table-column>
            <el-table-column label="创建时间" min-width="150">
              <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
            </el-table-column>
            <el-table-column v-if="canWrite" label="操作" width="100">
              <template #default="{ row }">
                <el-button
                  v-if="row.status === 'active'"
                  link
                  type="danger"
                  @click="revokeKey(row)"
                >
                  吊销
                </el-button>
              </template>
            </el-table-column>
          </el-table>
        </el-card>

        <el-dialog v-model="showIssue" title="签发 API Key" width="520">
          <el-form label-width="120px">
            <el-form-item label="备注">
              <el-input v-model="issueForm.name" placeholder="如 prod / staging（可选）" />
            </el-form-item>
            <el-form-item label="有效期（天）">
              <el-input-number v-model="issueForm.expires_in_days" :min="1" :max="3650" placeholder="留空 = 永久" />
            </el-form-item>
          </el-form>
          <template #footer>
            <el-button @click="showIssue = false">取消</el-button>
            <el-button type="primary" :loading="issuing" @click="submitIssue">签发</el-button>
          </template>
        </el-dialog>

        <el-dialog
          v-model="showSecret"
          title="API Key 明文（仅展示一次）"
          width="560"
          :close-on-click-modal="false"
          :show-close="false"
        >
          <el-alert
            title="此 key 只显示一次，关闭后无法找回；请通过安全渠道交付给对接方。"
            type="warning"
            :closable="false"
            style="margin-bottom: 12px"
          />
          <div class="secret-block">{{ issuedKey?.api_key }}</div>
          <div class="hint" style="margin-top: 12px">
            调用方式：<code>Authorization: Bearer {{ issuedKey?.key_prefix }}…</code>（或 X-API-Key 头）
          </div>
          <template #footer>
            <el-button @click="copyKey">复制</el-button>
            <el-button type="primary" @click="confirmKeySaved">我已保存</el-button>
          </template>
        </el-dialog>
      </el-tab-pane>

      <!-- 3. 访问授权 -->
      <el-tab-pane label="访问授权" name="grants">
        <el-card style="margin-bottom: 12px">
          <template #header>
            <b>表 ACL</b>
            <span class="hint" style="margin-left: 8px">应用可查询的表；授权某表默认全列可查，可配置禁查列与行过滤</span>
          </template>
          <TableAclEditor v-model="aclDraft" />
          <div style="margin-top: 12px">
            <el-button v-if="canWrite" type="primary" :loading="savingAcl" @click="saveAcl">保存表 ACL</el-button>
          </div>
        </el-card>
        <el-card>
          <template #header>
            <b>SQL 模板白名单</b>
            <span class="hint" style="margin-left: 8px">应用可调用的模板取数接口（引用内容仓库的 SQL 模板资产）</span>
          </template>
          <el-select
            v-model="templateDraft"
            multiple
            filterable
            placeholder="选择允许调用的 SQL 模板"
            style="width: 100%"
            :disabled="!canWrite"
          >
            <el-option
              v-for="t in templateOptions"
              :key="t.code"
              :label="`${t.name}（${t.code}）${t.enabled ? '' : '［已停用］'}`"
              :value="t.code"
            />
          </el-select>
          <div style="margin-top: 12px">
            <el-button v-if="canWrite" type="primary" :loading="savingTpl" @click="saveTemplates">保存白名单</el-button>
          </div>
        </el-card>
      </el-tab-pane>

      <!-- 4. 审计与统计 -->
      <!-- 统计与明细是两件事：统计归「用量分析」（与看板同一份聚合），
           明细留在详情页——排障是应用详情的本职。 -->
      <el-tab-pane label="调用明细" name="audit">
        <AppUsagePanel v-if="detail" :app-code="detail.code" />

        <el-card v-loading="auditLoading">
          <template #header>
            <b>调用明细</b>
            <el-select v-model="auditOkFilter" size="small" style="width: 140px; margin-left: 12px" @change="loadAudit">
              <el-option label="全部" value="" />
              <el-option label="仅成功" value="ok" />
              <el-option label="仅失败" value="fail" />
            </el-select>
            <el-button size="small" style="margin-left: 8px" @click="loadAudit">刷新</el-button>
          </template>
          <el-table :data="auditItems" size="small" stripe>
            <el-table-column label="时间" min-width="150">
              <template #default="{ row }">{{ formatDateTime(row.ts) }}</template>
            </el-table-column>
            <el-table-column prop="tool" label="接口" min-width="150" />
            <el-table-column label="涉及表" min-width="180">
              <template #default="{ row }">{{ (row.tables ?? []).join(', ') || '—' }}</template>
            </el-table-column>
            <el-table-column label="结果" width="90">
              <template #default="{ row }">
                <el-tag v-if="row.ok" type="success" size="small">成功</el-tag>
                <el-tag v-else type="danger" size="small">{{ row.err_code || '失败' }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="rows_returned" label="行数" width="80" />
            <el-table-column label="耗时" width="90">
              <template #default="{ row }">
                {{ row.latency_ms != null ? row.latency_ms + ' ms' : '—' }}
              </template>
            </el-table-column>
          </el-table>
        </el-card>
      </el-tab-pane>

      <!-- 5. 在线试跑 -->
      <el-tab-pane v-if="canWrite" label="在线试跑" name="dryRun">
        <el-card>
          <el-alert
            type="info"
            :closable="false"
            show-icon
            style="margin-bottom: 12px"
            title="以该应用身份试跑：与线上接口走完全相同的校验/ACL/脱敏链路，结果即对接方将拿到的结果；不占应用限流额度。"
          />
          <el-form label-width="110px">
            <el-form-item label="试跑模式">
              <el-radio-group v-model="dryRunMode">
                <el-radio-button value="template">模板取数</el-radio-button>
                <el-radio-button value="sql">自由 SQL</el-radio-button>
              </el-radio-group>
            </el-form-item>

            <template v-if="dryRunMode === 'template'">
              <el-form-item label="模板">
                <el-select v-model="dryRunTemplate" filterable placeholder="选择白名单内的模板" style="width: 100%">
                  <el-option
                    v-for="c in detail.template_codes"
                    :key="c"
                    :label="templateLabel(c)"
                    :value="c"
                  />
                </el-select>
              </el-form-item>
              <el-form-item v-for="p in dryRunParamsSchema" :key="p.name" :label="String(p.name)">
                <el-input
                  v-model="dryRunParams[String(p.name)]"
                  :placeholder="String(p.description ?? '')"
                />
              </el-form-item>
              <el-form-item v-if="dryRunTemplateSql" label="模板 SQL">
                <SqlView :sql="dryRunTemplateSql" />
              </el-form-item>
            </template>

            <el-form-item v-else label="SQL">
              <div style="width: 100%">
                <CodeEditor v-model="dryRunSql" language="sql" height="200px" />
                <div v-if="!detail.allow_free_sql" class="hint" style="margin-top: 4px">
                  注意：该应用当前<b>未开启</b>自由 SQL，试跑不受限，但对接方线上调用 /api/v1/query 会得到 403。
                </div>
              </div>
            </el-form-item>

            <el-form-item>
              <el-button type="primary" :loading="dryRunning" @click="runDryRun">试跑</el-button>
            </el-form-item>
          </el-form>

          <template v-if="dryRunResult">
            <el-divider />
            <div class="hint" style="margin-bottom: 8px">
              返回 {{ dryRunResult.row_count }} 行 ｜ 耗时 {{ dryRunResult.elapsed_ms }} ms
              <template v-if="dryRunResult.auto_limit_applied">
                ｜ 已自动注入 LIMIT {{ dryRunResult.effective_limit }}
              </template>
              <template v-if="dryRunResult.auto_limit_truncated">
                ｜ <b style="color: #e6a23c">LIMIT 被截断至 {{ dryRunResult.effective_limit }}</b>
              </template>
            </div>
            <el-table :data="dryRunRows" size="small" stripe max-height="360">
              <el-table-column
                v-for="(c, i) in dryRunResult.columns"
                :key="c"
                :label="c"
                :prop="`c${i}`"
                min-width="120"
                show-overflow-tooltip
              />
            </el-table>
          </template>
        </el-card>
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import StatusTag from '../../components/StatusTag.vue'
import TableAclEditor from '../../components/TableAclEditor.vue'
import CodeEditor from '../../components/CodeEditor.vue'
import SqlView from '../../components/SqlView.vue'
import AppUsagePanel from '../analytics/panels/AppUsagePanel.vue'
import {
  dataAppsApi,
  type CreateKeyResp,
  type DataAppAuditItem,
  type DataAppDetail,
  type DataAppKey,
  type DryRunResp,
} from '../../api/dataApps'
import { sqlTemplatesApi, type SqlTemplateDetail } from '../../api/content'
import type { TableAclEntry } from '../../api/rolePacks'
import { useAuthStore } from '../../stores/auth'
import { formatDateTime } from '../../utils/format'
import { copyText } from '../../utils/clipboard'
import { enabledOrSelected } from '../../utils/enabledOrSelected'

const route = useRoute()
const auth = useAuthStore()
const appId = computed(() => Number(route.params.id))
const canWrite = computed(() => auth.hasPerm('data_apps.write'))

const detail = ref<DataAppDetail | null>(null)
const loading = ref(false)
const activeTab = ref('basic')

// ---------- 基本信息 ----------
const basicForm = reactive({
  name: '',
  description: '',
  status: 'active' as 'active' | 'disabled' | 'archived',
  allow_free_sql: false,
  rate_per_second: undefined as number | undefined,
  rate_per_minute: undefined as number | undefined,
})
const savingBasic = ref(false)

function syncBasicForm(d: DataAppDetail) {
  basicForm.name = d.name
  basicForm.description = d.description ?? ''
  basicForm.status = d.status as typeof basicForm.status
  basicForm.allow_free_sql = d.allow_free_sql
  basicForm.rate_per_second = d.rate_per_second ?? undefined
  basicForm.rate_per_minute = d.rate_per_minute ?? undefined
}

async function saveBasic() {
  savingBasic.value = true
  try {
    await dataAppsApi.patch(appId.value, {
      name: basicForm.name,
      description: basicForm.description,
      status: basicForm.status,
      allow_free_sql: basicForm.allow_free_sql,
      rate_per_second: basicForm.rate_per_second ?? undefined,
      rate_per_minute: basicForm.rate_per_minute ?? undefined,
      clear_rate_limit:
        basicForm.rate_per_second == null && basicForm.rate_per_minute == null,
    })
    ElMessage.success('已保存')
    await load()
  } finally {
    savingBasic.value = false
  }
}

// ---------- API keys ----------
const showIssue = ref(false)
const issuing = ref(false)
const issueForm = reactive({ name: '', expires_in_days: undefined as number | undefined })
const showSecret = ref(false)
const issuedKey = ref<CreateKeyResp | null>(null)

async function submitIssue() {
  issuing.value = true
  try {
    issuedKey.value = await dataAppsApi.issueKey(appId.value, {
      name: issueForm.name.trim() || undefined,
      expires_in_days: issueForm.expires_in_days ?? undefined,
    })
    showIssue.value = false
    showSecret.value = true
  } finally {
    issuing.value = false
  }
}

async function copyKey() {
  if (issuedKey.value) {
    await copyText(issuedKey.value.api_key)
    ElMessage.success('已复制')
  }
}

async function confirmKeySaved() {
  showSecret.value = false
  issuedKey.value = null
  issueForm.name = ''
  issueForm.expires_in_days = undefined
  await load()
}

async function revokeKey(key: DataAppKey) {
  await ElMessageBox.confirm(
    `吊销后使用 ${key.key_prefix}… 的调用方将立即收到 401，且不可恢复。确认吊销？`,
    '吊销 API Key',
    { type: 'warning', confirmButtonText: '吊销', cancelButtonText: '取消' },
  )
  await dataAppsApi.revokeKey(appId.value, key.id)
  ElMessage.success('已吊销')
  await load()
}

// ---------- 访问授权 ----------
const aclDraft = ref<TableAclEntry[]>([])
const savingAcl = ref(false)
const templateDraft = ref<string[]>([])
const savingTpl = ref(false)
const allTemplates = ref<Array<{ id: number; code: string; name: string; enabled: boolean }>>([])
const templateOptions = computed(() => enabledOrSelected(allTemplates.value, templateDraft.value))

async function saveAcl() {
  const bad = aclDraft.value.filter((e) => !e.table_name)
  if (bad.length) {
    ElMessage.warning('存在未选择表名的 ACL 条目')
    return
  }
  savingAcl.value = true
  try {
    const stats = await dataAppsApi.replaceAcl(appId.value, aclDraft.value)
    ElMessage.success(`已保存 ${stats.count} 张表的 ACL`)
    await load()
  } finally {
    savingAcl.value = false
  }
}

async function saveTemplates() {
  savingTpl.value = true
  try {
    const stats = await dataAppsApi.replaceTemplates(appId.value, templateDraft.value)
    ElMessage.success(`已保存 ${stats.count} 个模板的白名单`)
    await load()
  } finally {
    savingTpl.value = false
  }
}

// ---------- 审计与统计 ----------
const auditItems = ref<DataAppAuditItem[]>([])
const auditLoading = ref(false)
const auditOkFilter = ref('')



async function loadAudit() {
  auditLoading.value = true
  try {
    auditItems.value = await dataAppsApi.audit(appId.value, {
      ok: auditOkFilter.value === 'ok' ? true : auditOkFilter.value === 'fail' ? false : undefined,
    })
  } finally {
    auditLoading.value = false
  }
}

watch(activeTab, (tab) => {
  if (tab === 'audit') {
    void loadAudit()
  }
})

// ---------- 在线试跑 ----------
const dryRunMode = ref<'template' | 'sql'>('template')
const dryRunTemplate = ref('')
const dryRunParams = reactive<Record<string, string>>({})
const dryRunSql = ref('SELECT 1')
const dryRunning = ref(false)
const dryRunResult = ref<DryRunResp | null>(null)
const templateDetailCache = ref<Record<string, SqlTemplateDetail>>({})

function templateLabel(code: string): string {
  const t = allTemplates.value.find((x) => x.code === code)
  return t ? `${t.name}（${code}）` : code
}

const dryRunTemplateDetail = computed(() => templateDetailCache.value[dryRunTemplate.value])
const dryRunTemplateSql = computed(() => dryRunTemplateDetail.value?.sql ?? '')
const dryRunParamsSchema = computed(
  () => (dryRunTemplateDetail.value?.params_schema ?? []) as Array<Record<string, unknown>>,
)

watch(dryRunTemplate, async (code) => {
  dryRunResult.value = null
  Object.keys(dryRunParams).forEach((k) => delete dryRunParams[k])
  if (!code || templateDetailCache.value[code]) return
  const item = allTemplates.value.find((x) => x.code === code)
  if (item) {
    templateDetailCache.value[code] = await sqlTemplatesApi.get(item.id)
  }
})

const dryRunRows = computed(() => {
  if (!dryRunResult.value) return []
  return dryRunResult.value.rows.map((r) => {
    const obj: Record<string, unknown> = {}
    r.forEach((v, i) => (obj[`c${i}`] = v))
    return obj
  })
})

async function runDryRun() {
  dryRunResult.value = null
  if (dryRunMode.value === 'template' && !dryRunTemplate.value) {
    ElMessage.warning('请先选择模板')
    return
  }
  dryRunning.value = true
  try {
    dryRunResult.value = await dataAppsApi.dryRun(appId.value, {
      mode: dryRunMode.value,
      sql: dryRunMode.value === 'sql' ? dryRunSql.value : undefined,
      template_code: dryRunMode.value === 'template' ? dryRunTemplate.value : undefined,
      params: dryRunMode.value === 'template' ? { ...dryRunParams } : undefined,
    })
  } finally {
    dryRunning.value = false
  }
}

// ---------- 加载 ----------
async function load() {
  loading.value = true
  try {
    const d = await dataAppsApi.get(appId.value)
    detail.value = d
    syncBasicForm(d)
    aclDraft.value = d.acl.map((e) => ({ ...e }))
    templateDraft.value = [...d.template_codes]
  } finally {
    loading.value = false
  }
}

onMounted(async () => {
  await Promise.all([
    load(),
    sqlTemplatesApi
      .list()
      .then((list) => {
        allTemplates.value = list.map((t) => ({
          id: t.id,
          code: t.code,
          name: t.name,
          enabled: t.enabled,
        }))
      })
      .catch(() => {
        allTemplates.value = []
      }),
  ])
})
</script>

<style scoped>
.head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
}
.head__title {
  font-size: 18px;
  font-weight: 600;
  display: flex;
  align-items: center;
  gap: 10px;
}
.head__code {
  font-family: monospace;
  font-size: 13px;
  color: #909399;
}
.head__desc {
  color: #909399;
  font-size: 13px;
  margin-top: 6px;
}
.hint {
  color: #909399;
  font-size: 12px;
  line-height: 1.5;
}
.secret-block {
  font-family: monospace;
  font-size: 14px;
  background: #f5f7fa;
  border: 1px solid #e4e7ed;
  border-radius: 4px;
  padding: 12px;
  word-break: break-all;
}
.stat-cards {
  display: flex;
  gap: 16px;
}
.stat-card {
  flex: 1;
  background: #fafbfc;
  border: 1px solid #e4e7ed;
  border-radius: 6px;
  padding: 14px 18px;
  text-align: center;
}
.stat-card__num {
  font-size: 22px;
  font-weight: 600;
}
.stat-card__label {
  color: #909399;
  font-size: 12px;
  margin-top: 4px;
}
</style>
