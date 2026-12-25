<template>
  <el-page-header @back="goBack" :content="`撰写新版本 — ${code}`" />

  <el-alert
    v-if="hint.code"
    type="warning"
    :closable="false"
    style="margin-top: 12px"
    :title="`本次重组将引入 ${hintKindLabel} 「${hint.code}」 → ${hint.newVersion}`"
    description="保存新版本后，相关内容变更将自动标记为已消化。"
  />

  <el-alert
    v-if="draftAvailable"
    type="info"
    show-icon
    :closable="false"
    style="margin-top: 12px"
    title="检测到未提交草稿"
    :description="`上次编辑于 ${draftSavedAt}，是否恢复？`"
  >
    <template #default>
      <div style="margin-top: 6px">
        上次编辑于 {{ draftSavedAt }}
        <el-button size="small" type="primary" @click="restoreDraft">恢复草稿</el-button>
        <el-button size="small" @click="discardDraft">忽略并重新开始</el-button>
      </div>
    </template>
  </el-alert>

  <el-form
    label-width="160px"
    style="max-width: 920px; margin-top: 16px"
    :model="form"
  >
    <el-form-item label="version" required>
      <el-input v-model="form.version" placeholder="如 v2 / 2025.05.13" />
      <div class="form-hint">格式：YYYY.MM.DD.N（如 2026.05.13.1）</div>
    </el-form-item>

    <el-form-item label="system_prompt_code" required>
      <el-select
        v-model="form.system_prompt_code"
        filterable
        placeholder="选择系统提示词（仅启用）"
        style="width: 100%"
      >
        <el-option
          v-for="opt in activeAssets.systemPrompt"
          :key="opt.code"
          :label="`${opt.code} — ${opt.name}`"
          :value="opt.code"
        />
      </el-select>
    </el-form-item>

    <el-form-item label="sql_template_codes">
      <div class="select-with-actions">
        <el-select
          v-model="selectedCodes.sql"
          multiple
          filterable
          placeholder="选择 SQL 模板（仅启用）"
          style="width: 100%"
        >
          <el-option
            v-for="opt in activeAssets.sql"
            :key="opt.code"
            :label="`${opt.code} — ${opt.name}`"
            :value="opt.code"
          />
        </el-select>
        <div class="quick-actions">
          <el-button link size="small" @click="selectedCodes.sql = activeAssets.sql.map((o) => o.code)">全选</el-button>
          <el-button link size="small" @click="selectedCodes.sql = []">清空</el-button>
        </div>
      </div>
    </el-form-item>
    <el-form-item label="metric_codes">
      <div class="select-with-actions">
        <el-select
          v-model="selectedCodes.metric"
          multiple
          filterable
          placeholder="选择指标（仅启用）"
          style="width: 100%"
        >
          <el-option
            v-for="opt in activeAssets.metric"
            :key="opt.code"
            :label="`${opt.code} — ${opt.name}`"
            :value="opt.code"
          />
        </el-select>
        <div class="quick-actions">
          <el-button link size="small" @click="selectedCodes.metric = activeAssets.metric.map((o) => o.code)">全选</el-button>
          <el-button link size="small" @click="selectedCodes.metric = []">清空</el-button>
        </div>
      </div>
    </el-form-item>
    <el-form-item label="method_codes">
      <div class="select-with-actions">
        <el-select
          v-model="selectedCodes.method"
          multiple
          filterable
          placeholder="选择方法（仅启用）"
          style="width: 100%"
        >
          <el-option
            v-for="opt in activeAssets.method"
            :key="opt.code"
            :label="`${opt.code} — ${opt.name}`"
            :value="opt.code"
          />
        </el-select>
        <div class="quick-actions">
          <el-button link size="small" @click="selectedCodes.method = activeAssets.method.map((o) => o.code)">全选</el-button>
          <el-button link size="small" @click="selectedCodes.method = []">清空</el-button>
        </div>
      </div>
    </el-form-item>

    <el-form-item label="workflow_codes">
      <div class="select-with-actions">
        <el-select
          v-model="selectedCodes.workflow"
          multiple
          filterable
          placeholder="选择工作流（仅启用）"
          style="width: 100%"
        >
          <el-option
            v-for="opt in activeAssets.workflow"
            :key="opt.code"
            :label="`${opt.code} — ${opt.name}`"
            :value="opt.code"
          />
        </el-select>
        <div class="quick-actions">
          <el-button link size="small" @click="selectedCodes.workflow = activeAssets.workflow.map((o) => o.code)">全选</el-button>
          <el-button link size="small" @click="selectedCodes.workflow = []">清空</el-button>
        </div>
      </div>
    </el-form-item>

    <el-form-item label="table_acl">
      <el-alert
        v-if="scoped"
        type="info"
        :closable="false"
        show-icon
        title="角色运营只能在当前发布版本的表范围内调整：不能新增表、放开禁查列或改行过滤；需要扩大范围请移交全量视角运营。"
        style="margin-bottom: 8px"
      />
      <TableAclEditor v-model="tableAcl" />
    </el-form-item>

    <el-alert
      type="info"
      :closable="false"
      title="三件套（tables.md / metrics.md / methods.md）为只读派生物"
      description="由内容仓库与上方 table_acl 自动生成。如需调整请前往「内容仓库」或修改 table_acl。"
      style="margin: 8px 0 16px"
    />

    <el-form-item label="change_summary">
      <el-input
        v-model="form.change_summary"
        type="textarea"
        :rows="2"
        placeholder="本次版本变更摘要"
      />
    </el-form-item>

    <el-form-item>
      <el-button type="primary" :loading="loading" @click="submit">
        提交版本
      </el-button>
      <el-button :loading="proposalLoading" @click="submitProposal">
        提交为提案
      </el-button>
      <el-button @click="goBack">取消</el-button>
      <span class="form-hint" style="margin-left: 12px">
        草稿自动保存于浏览器本地（{{ autosaveStatus }}）
      </span>
    </el-form-item>
  </el-form>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { COMPOSE_WARNINGS_TITLE, notifyWarnings } from '../../utils/assetWarnings'
import type { AxiosError } from 'axios'
import {
  rolePacksApi,
  type ComposeVersionReq,
  type TableAclEntry,
} from '../../api/rolePacks'
import { changeProposalApi } from '../../api/changeProposals'
import {
  methodsApi,
  metricsApi,
  sqlTemplatesApi,
  systemPromptsApi,
  workflowsApi,
  type ContentListItem,
} from '../../api/content'
import TableAclEditor from '../../components/TableAclEditor.vue'
import { useDirtyGuard } from '../../composables/useDirtyGuard'
import { useAuthStore } from '../../stores/auth'
import { useLocalDraft } from '../../utils/localDraft'
import { formatDateTime } from '../../utils/format'
import { handleAssetConflict } from '../../composables/useAssetConflictResolver'

const route = useRoute()
const scoped = computed(() => useAuthStore().scopedRolePack !== null)
const router = useRouter()
const code = route.params.code as string

const hint = reactive({
  kind: (route.query.hint_kind as string) ?? '',
  code: (route.query.hint_code as string) ?? '',
  newVersion: (route.query.hint_new_version as string) ?? '',
})
const hintKindLabel = computed(
  () =>
    ({ metric: '指标', method: '方法论', table: '表' }[hint.kind] ?? hint.kind),
)

const VERSION_RE = /^\d{4}\.\d{2}\.\d{2}\.\d+$/

const form = reactive({
  version: (route.query.v as string) ?? '',
  system_prompt_code: '',
  change_summary: '',
})
const selectedCodes = reactive<{
  sql: string[]
  metric: string[]
  method: string[]
  workflow: string[]
}>({
  sql: [],
  metric: [],
  method: [],
  workflow: [],
})
const activeAssets = reactive<{
  sql: ContentListItem[]
  metric: ContentListItem[]
  method: ContentListItem[]
  systemPrompt: ContentListItem[]
  workflow: ContentListItem[]
}>({ sql: [], metric: [], method: [], systemPrompt: [], workflow: [] })

async function loadAssets() {
  const [sql, metric, method, systemPrompt, workflow] = await Promise.all([
    sqlTemplatesApi.list(),
    metricsApi.list(),
    methodsApi.list(),
    systemPromptsApi.list(),
    workflowsApi.list(),
  ])
  activeAssets.sql = sql.filter((a) => a.enabled)
  activeAssets.metric = metric.filter((a) => a.enabled)
  activeAssets.method = method.filter((a) => a.enabled)
  activeAssets.systemPrompt = systemPrompt.filter((a) => a.enabled)
  activeAssets.workflow = workflow.filter((a) => a.enabled)
}

async function loadBasedOn(version: string) {
  try {
    const m = await rolePacksApi.getManifest(code, version)
    form.system_prompt_code = m.system_prompt_code ?? ''
    selectedCodes.sql = (m.sql_templates ?? []).map((t) => t.id)
    selectedCodes.metric = [...(m.metric_codes ?? [])]
    selectedCodes.method = [...(m.method_codes ?? [])]
    selectedCodes.workflow = [...(m.workflow_codes ?? [])]
    tableAcl.value = (m.table_acl ?? []).map((e) => ({ ...e }))
    ElMessage.success(`已基于 ${version} 预填表单`)
  } catch {
    // 拦截器已 toast
  }
}

const tableAcl = ref<TableAclEntry[]>([])

const loading = ref(false)
const proposalLoading = ref(false)

// ---- 草稿自动保存与恢复 ----
interface DraftSnapshot {
  form: typeof form
  selectedCodes: typeof selectedCodes
  tableAcl: TableAclEntry[]
  savedAt: string
}

const draft = useLocalDraft<DraftSnapshot>(`compose:${code}`)
const draftAvailable = ref(false)
const draftSavedAt = ref('')
const autosaveStatus = ref('待编辑')

function snapshot(): DraftSnapshot {
  return {
    form: {
      version: form.version,
      system_prompt_code: form.system_prompt_code,
      change_summary: form.change_summary,
    },
    selectedCodes: {
      sql: [...selectedCodes.sql],
      metric: [...selectedCodes.metric],
      method: [...selectedCodes.method],
      workflow: [...selectedCodes.workflow],
    },
    tableAcl: JSON.parse(JSON.stringify(tableAcl.value)),
    savedAt: new Date().toISOString(),
  }
}

function isFormPristine(): boolean {
  return (
    !form.version
    && !form.system_prompt_code
    && !form.change_summary
    && selectedCodes.sql.length === 0
    && selectedCodes.metric.length === 0
    && selectedCodes.method.length === 0
    && selectedCodes.workflow.length === 0
    && tableAcl.value.length === 0
  )
}

function restoreDraft() {
  const d = draft.load()
  if (!d) return
  form.version = d.form.version
  form.system_prompt_code = d.form.system_prompt_code
  form.change_summary = d.form.change_summary
  selectedCodes.sql = d.selectedCodes.sql
  selectedCodes.metric = d.selectedCodes.metric
  selectedCodes.method = d.selectedCodes.method
  selectedCodes.workflow = d.selectedCodes.workflow ?? []
  tableAcl.value = d.tableAcl
  draftAvailable.value = false
  ElMessage.success('已恢复草稿')
}

function discardDraft() {
  draft.clear()
  draftAvailable.value = false
}

const autosaveEnabled = ref(false)
let autosaveTimer: ReturnType<typeof setTimeout> | null = null
watch(
  () => [form, selectedCodes, tableAcl],
  () => {
    if (!autosaveEnabled.value) return
    if (isFormPristine()) return
    if (autosaveTimer) clearTimeout(autosaveTimer)
    autosaveTimer = setTimeout(() => {
      draft.save(snapshot())
      autosaveStatus.value = `已保存 ${formatDateTime(new Date())}`
    }, 800)
  },
  { deep: true },
)

useDirtyGuard({ isDirty: () => !isFormPristine() })

onMounted(async () => {
  await loadAssets()
  const existing = draft.load()
  const basedOn = route.query.based_on as string | undefined
  if (existing) {
    draftAvailable.value = true
    draftSavedAt.value = formatDateTime(existing.savedAt)
  } else if (basedOn) {
    await loadBasedOn(basedOn)
  }
  // loadBasedOn 写入 form 会触发 watch，但此时还没启用 autosave，避免立刻落一份冗余草稿
  autosaveEnabled.value = true
})

function buildPayload(): ComposeVersionReq | null {
  if (!form.version || !form.system_prompt_code) {
    ElMessage.warning('version 与 system_prompt_code 必填')
    return null
  }
  if (!VERSION_RE.test(form.version)) {
    ElMessage.warning('版本号格式须为 YYYY.MM.DD.N（如 2026.05.13.1）')
    return null
  }

  return {
    version: form.version,
    system_prompt_code: form.system_prompt_code,
    sql_template_codes: [...selectedCodes.sql],
    metric_codes: [...selectedCodes.metric],
    method_codes: [...selectedCodes.method],
    workflow_codes: [...selectedCodes.workflow],
    table_acl: [...tableAcl.value],
    change_summary: form.change_summary || null,
  }
}

async function submit() {
  const payload = buildPayload()
  if (!payload) return
  loading.value = true
  try {
    const res = await rolePacksApi.composeVersion(code, payload)
    ElMessage.success('版本已创建（草稿）')
    notifyWarnings(res.warnings, COMPOSE_WARNINGS_TITLE)
    draft.clear()
    autosaveStatus.value = '已提交'
    // 提交后清空表单以让 useDirtyGuard 判定为干净，避免离开提醒
    resetForm()
    router.push(`/role-packs/${code}`)
  } catch (e) {
    await handleAssetConflict(e as AxiosError, {
      metric: computed({ get: () => selectedCodes.metric, set: (v) => (selectedCodes.metric = v) }),
      method: computed({ get: () => selectedCodes.method, set: (v) => (selectedCodes.method = v) }),
      sql_template: computed({ get: () => selectedCodes.sql, set: (v) => (selectedCodes.sql = v) }),
      workflow: computed({ get: () => selectedCodes.workflow, set: (v) => (selectedCodes.workflow = v) }),
    })
  } finally {
    loading.value = false
  }
}

async function submitProposal() {
  const payload = buildPayload()
  if (!payload) return
  proposalLoading.value = true
  try {
    const proposal = await changeProposalApi.create({
      target_kind: 'role_pack_version',
      target_code: code,
      kind: 'new',
      summary: `创建角色包版本 ${payload.version}`,
    })
    await changeProposalApi.addRevision(proposal.id, {
      source: 'human',
      payload: payload as unknown as Record<string, unknown>,
      rationale: payload.change_summary || `从 ${code} 版本撰写页提交`,
    })
    ElMessage.success('角色包版本提案已提交')
    draft.clear()
    autosaveStatus.value = '已提交提案'
    resetForm()
    router.push(`/change-proposals/${proposal.id}`)
  } catch {
    // 拦截器已 toast
  } finally {
    proposalLoading.value = false
  }
}

function resetForm() {
  form.version = ''
  form.system_prompt_code = ''
  form.change_summary = ''
  selectedCodes.sql = []
  selectedCodes.metric = []
  selectedCodes.method = []
  selectedCodes.workflow = []
  tableAcl.value = []
}

function goBack() {
  router.push(`/role-packs/${code}`)
}
</script>

<style scoped>
.select-with-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
}
.select-with-actions :deep(.el-select) {
  flex: 1;
  min-width: 0;
}
.quick-actions {
  display: flex;
  flex-direction: row;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}
.form-hint {
  font-size: 12px;
  color: #909399;
  margin-top: 4px;
}
</style>
