<template>
  <el-page-header @back="$router.push('/role-packs')" content="角色包详情">
    <template v-if="!scoped" #extra>
      <el-button
        v-if="detail?.status === 'archived'"
        type="primary"
        :loading="busy"
        @click="onRestoreClick"
      >
        恢复角色包
      </el-button>
      <el-button
        v-else
        type="danger"
        :disabled="!detail"
        :loading="busy"
        @click="onArchiveClick"
      >
        归档角色包
      </el-button>
    </template>
  </el-page-header>

  <el-descriptions
    v-if="detail"
    title="基本信息"
    border
    :column="3"
    style="margin-top: 16px"
  >
    <el-descriptions-item label="code">{{ detail.code }}</el-descriptions-item>
    <el-descriptions-item label="名称">{{ detail.name }}</el-descriptions-item>
    <el-descriptions-item label="状态">
      <StatusTag :status="detail.status" kind="asset" />
    </el-descriptions-item>
    <el-descriptions-item label="当前版本">
      {{ detail.current_version ?? '—' }}
    </el-descriptions-item>
    <el-descriptions-item label="描述" :span="2">
      {{ detail.description || '—' }}
    </el-descriptions-item>
  </el-descriptions>

  <el-card v-if="detail" shadow="never" style="margin-top: 16px">
    <template #header>
      <div style="display: flex; justify-content: space-between; align-items: center">
        <span>
          绑定运营
          <el-tooltip
            placement="top"
            content="角色包与后台运营一对一绑定；被绑定的运营在后台仅可维护本角色包：审批反馈与素材、审核提案、组装版本并发布"
          >
            <el-icon style="margin-left: 4px; color: #909399"><InfoFilled /></el-icon>
          </el-tooltip>
        </span>
        <div v-if="canWriteRp && !scoped">
          <el-button size="small" type="primary" @click="openBindDialog">
            {{ operator?.bound ? '换绑' : '绑定运营' }}
          </el-button>
          <el-button v-if="operator?.bound" size="small" type="danger" @click="onUnbindClick">
            解绑
          </el-button>
        </div>
      </div>
    </template>
    <div v-if="operatorLoading" style="color: #909399">加载中…</div>
    <el-descriptions v-else-if="operator?.bound" border :column="3">
      <el-descriptions-item label="运营账号">
        <router-link :to="`/admin-users/${operator.admin_user_id}`">
          {{ operator.display_name }}（{{ operator.username }}）
        </router-link>
        <el-tag
          v-if="operator.user_status === 'disabled'"
          type="danger"
          size="small"
          style="margin-left: 8px"
        >
          已停用
        </el-tag>
      </el-descriptions-item>
      <el-descriptions-item label="绑定时间">
        {{ formatDateTime(operator.granted_at ?? null) }}
      </el-descriptions-item>
      <el-descriptions-item label="操作人">{{ operator.granted_by || '—' }}</el-descriptions-item>
    </el-descriptions>
    <span v-else style="color: #909399">
      未绑定：本角色包的反馈由具备全局反馈权限的管理员处理。
    </span>
  </el-card>

  <el-dialog v-model="bindOpen" title="绑定角色运营" width="520px">
    <el-alert
      type="info"
      :closable="false"
      title="一个账号只能绑定一个角色包；绑定后自动挂载内置「角色运营」后台角色，仅可维护本角色包（反馈与素材审批、提案审核、组装版本并发布）。"
      style="margin-bottom: 12px"
    />
    <el-select
      v-model="bindUserId"
      filterable
      placeholder="选择后台账号（active、非超管）"
      style="width: 100%"
      :loading="bindUsersLoading"
    >
      <el-option
        v-for="u in bindableUsers"
        :key="u.id"
        :label="`${u.display_name}（${u.username}）${boundElsewhere(u) ? ` — 已绑 ${u.bound_role_pack!.name}` : ''}`"
        :value="u.id"
        :disabled="boundElsewhere(u)"
      />
    </el-select>
    <template #footer>
      <el-button @click="bindOpen = false">取消</el-button>
      <el-button type="primary" :loading="bindSaving" :disabled="!bindUserId" @click="confirmBind">
        绑定
      </el-button>
    </template>
  </el-dialog>

  <div class="page-toolbar" style="margin-top: 24px">
    <span style="color: #909399">版本时间线</span>
    <el-button type="primary" @click="$router.push(`/role-packs/${code}/compose?v=${nextVersion()}`)">
      撰写新版本
    </el-button>
  </div>

  <el-table
    :data="detail?.versions ?? []"
    border
    v-loading="loading"
    :row-class-name="rowClassName"
  >
    <el-table-column prop="version" label="版本" width="180" />
    <el-table-column label="状态" width="110">
      <template #default="{ row }">
        <StatusTag :status="row.status" kind="role_pack_version" />
      </template>
    </el-table-column>
    <el-table-column prop="change_summary" label="变更摘要" show-overflow-tooltip />
    <el-table-column label="发布时间" width="170">
      <template #default="{ row }">
        {{ formatDateTime(row.released_at) }}
      </template>
    </el-table-column>
    <el-table-column label="指派人数" width="110" align="center">
      <template #default="{ row }">
        <span v-if="scoped">{{ row.pinned_count }} 人</span>
        <el-button v-else link type="primary" @click="openPin(row.version)">
          {{ row.pinned_count }} 人
        </el-button>
      </template>
    </el-table-column>
    <el-table-column label="过时引用" width="130" align="center">
      <template #default="{ row }">
        <el-popover
          v-if="row.stale_ref_count > 0"
          placement="left"
          :width="360"
          trigger="hover"
        >
          <template #reference>
            <el-badge :value="row.stale_ref_count" type="warning">
              <el-tag type="warning" size="small">待重 compose</el-tag>
            </el-badge>
          </template>
          <el-table :data="row.stale_refs" border size="small" max-height="320">
            <el-table-column label="类型" width="100">
              <template #default="cell">{{ categoryLabel(cell.row.kind) }}</template>
            </el-table-column>
            <el-table-column prop="code" label="code" show-overflow-tooltip />
            <el-table-column label="过时原因" width="110">
              <template #default="cell">
                <el-tag type="warning" size="small">{{ staleLabel(cell.row.reason) }}</el-tag>
              </template>
            </el-table-column>
          </el-table>
        </el-popover>
        <span v-else style="color: var(--ht-text-muted)">—</span>
      </template>
    </el-table-column>
    <el-table-column label="操作" width="320" fixed="right">
      <template #default="{ row }">
        <el-button link type="info" @click="openManifest(row.version)">查看配置</el-button>
        <el-button v-if="!scoped" link type="primary" @click="openPin(row.version)">指派用户</el-button>
        <el-button
          v-if="row.status !== 'released'"
          link
          type="primary"
          @click="onReleaseClick(row.version)"
        >
          设为发布中
        </el-button>
        <el-button
          v-else-if="!scoped"
          link
          type="warning"
          @click="onUnreleaseClick(row.version, row.pinned_count ?? 0)"
        >
          下线
        </el-button>
      </template>
    </el-table-column>
  </el-table>

  <!-- 配置详情抽屉 -->
  <el-drawer
    v-model="manifestOpen"
    :title="`配置详情 — ${manifestVersion}`"
    size="60%"
    direction="rtl"
    @closed="editMode = false"
  >
    <div v-if="manifestLoading" style="text-align: center; padding: 40px">
      <el-icon class="is-loading" style="font-size: 24px"><Loading /></el-icon>
    </div>
    <template v-else-if="manifest">
      <!-- 工具栏 -->
      <div style="display: flex; justify-content: flex-end; margin-bottom: 16px; gap: 8px">
        <template v-if="!editMode">
          <el-button @click="startEdit">编辑</el-button>
        </template>
        <template v-else>
          <el-button @click="onCancelEdit">取消编辑</el-button>
          <el-button
            v-if="editingIsUnpublishedDraft"
            type="primary"
            :loading="saveLoading"
            @click="saveInPlace"
          >
            保存修改
          </el-button>
          <el-button
            :type="editingIsUnpublishedDraft ? 'default' : 'primary'"
            :loading="saveLoading"
            @click="saveAsNewVersion"
          >
            另存为新版本
          </el-button>
        </template>
      </div>

      <!-- 只读视图 -->
      <template v-if="!editMode">
        <el-descriptions border :column="1" style="margin-bottom: 20px">
          <el-descriptions-item label="system_prompt_code">
            {{ manifest.system_prompt_code }}
          </el-descriptions-item>
          <el-descriptions-item label="system_prompt（快照）">
            <pre class="manifest-pre">{{ manifest.system_prompt }}</pre>
          </el-descriptions-item>
        </el-descriptions>

        <el-collapse>
          <el-collapse-item name="references">
            <template #title>
              references（三件套·只读）
              <el-tooltip
                placement="top"
                content="由 table_acl × 内容仓库 active 资产在 compose 时自动派生"
              >
                <el-icon style="margin-left: 6px; color: #909399"><InfoFilled /></el-icon>
              </el-tooltip>
            </template>
            <ReferencesPreview :references="manifest.references ?? {}" />
          </el-collapse-item>
          <el-collapse-item
            v-if="manifest.sql_templates?.length"
            :title="`sql_templates（${manifest.sql_templates.length}）`"
            name="sql_templates"
          >
            <el-card
              v-for="tpl in manifest.sql_templates"
              :key="tpl.id"
              style="margin-bottom: 8px"
              shadow="never"
            >
              <template #header><b>{{ tpl.name }}</b> <span style="color: #909399">{{ tpl.id }}</span></template>
              <pre class="manifest-pre">{{ tpl.sql }}</pre>
            </el-card>
          </el-collapse-item>
          <el-collapse-item
            v-if="manifest.methods?.length"
            :title="`methods（${manifest.methods.length}，含可执行脚本）`"
            name="methods"
          >
            <el-card
              v-for="me in manifest.methods"
              :key="me.id"
              style="margin-bottom: 8px"
              shadow="never"
            >
              <template #header>
                <b>{{ me.name }}</b>
                <span style="color: #909399">{{ me.id }}</span>
                <span v-if="me.recommended_deps" style="color: #909399; margin-left: 8px">
                  推荐依赖：{{ me.recommended_deps }}
                </span>
              </template>
              <div v-if="me.params_schema?.length" style="margin-bottom: 8px">
                <span style="color: #909399">params_schema：</span>
                <pre class="manifest-pre">{{ JSON.stringify(me.params_schema, null, 2) }}</pre>
              </div>
              <pre class="manifest-pre">{{ me.script }}</pre>
            </el-card>
          </el-collapse-item>
          <el-collapse-item
            v-if="manifest.workflows?.length"
            :title="`workflows（${manifest.workflows.length}）`"
            name="workflows"
          >
            <el-card
              v-for="wf in manifest.workflows"
              :key="wf.id"
              style="margin-bottom: 8px"
              shadow="never"
            >
              <template #header><b>{{ wf.name }}</b> <span style="color: #909399">{{ wf.id }}</span></template>
              <pre class="manifest-pre">{{ wf.workflow_md }}</pre>
            </el-card>
          </el-collapse-item>
        </el-collapse>
      </template>

      <!-- 编辑视图 -->
      <el-form v-else label-width="180px" label-position="top">
        <el-form-item label="system_prompt_code">
          <el-select
            v-model="editForm.system_prompt_code"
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
              v-model="editForm.sqlCodes"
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
              <el-button link size="small" @click="editForm.sqlCodes = activeAssets.sql.map((o) => o.code)">全选</el-button>
              <el-button link size="small" @click="editForm.sqlCodes = []">清空</el-button>
            </div>
          </div>
        </el-form-item>
        <el-form-item label="metric_codes">
          <div class="select-with-actions">
            <el-select
              v-model="editForm.metricCodes"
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
              <el-button link size="small" @click="editForm.metricCodes = activeAssets.metric.map((o) => o.code)">全选</el-button>
              <el-button link size="small" @click="editForm.metricCodes = []">清空</el-button>
            </div>
          </div>
        </el-form-item>
        <el-form-item label="method_codes">
          <div class="select-with-actions">
            <el-select
              v-model="editForm.methodCodes"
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
              <el-button link size="small" @click="editForm.methodCodes = activeAssets.method.map((o) => o.code)">全选</el-button>
              <el-button link size="small" @click="editForm.methodCodes = []">清空</el-button>
            </div>
          </div>
        </el-form-item>
        <el-form-item label="workflow_codes">
          <div class="select-with-actions">
            <el-select
              v-model="editForm.workflowCodes"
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
              <el-button link size="small" @click="editForm.workflowCodes = activeAssets.workflow.map((o) => o.code)">全选</el-button>
              <el-button link size="small" @click="editForm.workflowCodes = []">清空</el-button>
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
          <TableAclEditor v-model="editForm.tableAcl" />
        </el-form-item>
        <el-form-item label="change_summary">
          <el-input v-model="editForm.change_summary" type="textarea" :rows="2" placeholder="本次版本变更摘要" />
        </el-form-item>
      </el-form>
    </template>
  </el-drawer>

  <el-drawer
    v-model="pinOpen"
    :title="`指派用户 — ${pinVersion}`"
    size="42%"
    direction="rtl"
  >
    <div v-if="pinLoading" style="text-align: center; padding: 40px">
      <el-icon class="is-loading" style="font-size: 24px"><Loading /></el-icon>
    </div>
    <template v-else>
      <el-alert
        type="info"
        :closable="false"
        title="只能从已绑定该角色包的 token 中选择；同一 token 在该角色包下只能 pin 一个版本，重新指派会自动迁移。"
        style="margin-bottom: 12px"
      />
      <el-input
        v-model="pinFilter"
        placeholder="按 user_label 搜索"
        clearable
        :prefix-icon="Search"
        style="margin-bottom: 8px"
      />
      <div style="margin-bottom: 12px; color: #606266; display: flex; gap: 16px; flex-wrap: wrap">
        <span>已绑定 {{ boundTokens.length }} 人</span>
        <span>已勾选 {{ pinSelection.length }} 人</span>
        <span :style="diffSummary.added.length ? 'color: #67c23a' : ''">将 +{{ diffSummary.added.length }}</span>
        <span :style="diffSummary.removed.length ? 'color: #f56c6c' : ''">将 -{{ diffSummary.removed.length }}</span>
      </div>
      <el-table :data="filteredBoundTokens" border max-height="520">
        <el-table-column width="56" align="center">
          <template #header>
            <el-checkbox
              :model-value="allSelected"
              :indeterminate="someSelected"
              @change="toggleAll"
            />
          </template>
          <template #default="{ row }">
            <el-checkbox
              :model-value="pinSelection.includes(row.token_id)"
              @change="(v: boolean) => togglePin(row.token_id, v)"
            />
          </template>
        </el-table-column>
        <el-table-column prop="user_label" label="user_label" />
        <el-table-column label="当前 pin" width="160">
          <template #default="{ row }">
            <el-tag v-if="row.pinned_version === pinVersion" type="success" size="small">
              本版本
            </el-tag>
            <el-tag
              v-else-if="row.pinned_version"
              type="warning"
              size="small"
            >
              {{ row.pinned_version }}
            </el-tag>
            <span v-else style="color: #c0c4cc">—</span>
          </template>
        </el-table-column>
      </el-table>
    </template>
    <template #footer>
      <el-button @click="pinOpen = false">取消</el-button>
      <el-button type="primary" :loading="pinSaving" @click="confirmSubmitPin">保存</el-button>
    </template>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { InfoFilled, Loading, Search } from '@element-plus/icons-vue'
import { COMPOSE_WARNINGS_TITLE, notifyWarnings } from '../../utils/assetWarnings'
import type { AxiosError } from 'axios'
import {
  rolePacksApi,
  type BoundTokenItem,
  type ManifestJson,
  type RolePackDetail,
  type RolePackOperatorInfo,
  type TableAclEntry,
} from '../../api/rolePacks'
import { adminUsersApi, type AdminUserListItem } from '../../api/adminUsers'
import { useAuthStore } from '../../stores/auth'
import {
  methodsApi,
  metricsApi,
  sqlTemplatesApi,
  systemPromptsApi,
  workflowsApi,
  type ContentListItem,
} from '../../api/content'
import TableAclEditor from '../../components/TableAclEditor.vue'
import ReferencesPreview from './ReferencesPreview.vue'
import StatusTag from '../../components/StatusTag.vue'
import { formatDateTime } from '../../utils/format'
import { confirmDanger } from '../../utils/confirmDanger'
import {
  deleteRolePackWithConfirm,
  restoreRolePackWithConfirm,
} from '../../utils/deleteRolePack'
import { suggestNextVersion, VERSION_RE } from '../../utils/version'
import { handleAssetConflict } from '../../composables/useAssetConflictResolver'
import { staleLabel, categoryLabel } from '../../utils/enums'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const code = route.params.code as string
const detail = ref<RolePackDetail | null>(null)
const loading = ref(false)
const busy = ref(false)

// —— 绑定运营（角色包 ↔ 后台账号 1:1）——
const canWriteRp = computed(() => auth.hasPerm('role_packs.write'))
// 角色运营（账号绑定了角色包）：只保留组装版本 / 保存草稿 / 设为发布中，其余写入口隐藏。
// 服务端以 scope_svc.OPERATOR_ROLE_PACK_ACTIONS 为准，这里只是不把点了必 403 的按钮摆出来。
const scoped = computed(() => auth.scopedRolePack !== null)
const operator = ref<RolePackOperatorInfo | null>(null)
const operatorLoading = ref(false)
const bindOpen = ref(false)
const bindUserId = ref<number | null>(null)
const bindUsersLoading = ref(false)
const bindSaving = ref(false)
const bindUsers = ref<AdminUserListItem[]>([])
// 超管天然全量可见，后端也会拒绝绑定，直接不列出。
const bindableUsers = computed(() => bindUsers.value.filter((u) => !u.is_super))
// 已绑到其它角色包的账号：选项禁用并在 label 标注（1:1 约束，需先解绑）。
const boundElsewhere = (u: AdminUserListItem) =>
  u.bound_role_pack != null && u.bound_role_pack.code !== code

async function loadOperator() {
  operatorLoading.value = true
  try {
    operator.value = await rolePacksApi.getOperator(code)
  } finally {
    operatorLoading.value = false
  }
}

async function openBindDialog() {
  bindOpen.value = true
  bindUserId.value = null
  bindUsersLoading.value = true
  try {
    bindUsers.value = await adminUsersApi.list()
  } finally {
    bindUsersLoading.value = false
  }
}

async function confirmBind() {
  if (!bindUserId.value) return
  if (operator.value?.bound && operator.value.admin_user_id !== bindUserId.value) {
    const target = bindUsers.value.find((u) => u.id === bindUserId.value)
    const ok = await confirmDanger({
      title: '确认换绑运营？',
      content: [
        `原运营 ${operator.value.display_name}（${operator.value.username}）将被解绑，并移除内置「角色运营」后台角色。`,
        `新运营：${target?.display_name ?? ''}（${target?.username ?? ''}）。`,
      ],
      confirmText: '确认换绑',
      type: 'warning',
    })
    if (!ok) return
  }
  bindSaving.value = true
  try {
    await rolePacksApi.bindOperator(code, bindUserId.value)
    ElMessage.success('已绑定')
    bindOpen.value = false
    await loadOperator()
  } finally {
    bindSaving.value = false
  }
}

async function onUnbindClick() {
  if (!operator.value?.bound) return
  const ok = await confirmDanger({
    title: '确认解绑运营？',
    content: [
      `将解绑 ${operator.value.display_name}（${operator.value.username}），并移除其内置「角色运营」后台角色。`,
      '解绑后本角色包的反馈回归具备全局反馈权限的管理员处理。',
    ],
    confirmText: '确认解绑',
    type: 'warning',
  })
  if (!ok) return
  await rolePacksApi.unbindOperator(code)
  ElMessage.success('已解绑')
  await loadOperator()
}

const pinOpen = ref(false)
const pinVersion = ref('')
const pinLoading = ref(false)
const pinSaving = ref(false)
const boundTokens = ref<BoundTokenItem[]>([])
const pinSelection = ref<number[]>([])
const pinSelectionInitial = ref<number[]>([])
const pinFilter = ref('')

const filteredBoundTokens = computed(() => {
  const kw = pinFilter.value.trim().toLowerCase()
  if (!kw) return boundTokens.value
  return boundTokens.value.filter((t) => t.user_label.toLowerCase().includes(kw))
})

const diffSummary = computed(() => {
  const before = new Set(pinSelectionInitial.value)
  const after = new Set(pinSelection.value)
  const labelOf = new Map(boundTokens.value.map((t) => [t.token_id, t.user_label]))
  const added: string[] = []
  const removed: string[] = []
  for (const id of after) if (!before.has(id)) added.push(labelOf.get(id) ?? String(id))
  for (const id of before) if (!after.has(id)) removed.push(labelOf.get(id) ?? String(id))
  return { added, removed }
})

const allSelected = computed(
  () =>
    filteredBoundTokens.value.length > 0
    && filteredBoundTokens.value.every((t) => pinSelection.value.includes(t.token_id)),
)
const someSelected = computed(() => {
  if (filteredBoundTokens.value.length === 0) return false
  const sel = filteredBoundTokens.value.filter((t) => pinSelection.value.includes(t.token_id)).length
  return sel > 0 && sel < filteredBoundTokens.value.length
})

const manifestOpen = ref(false)
const manifestVersion = ref('')
const manifest = ref<ManifestJson | null>(null)
const manifestLoading = ref(false)

// ever_released_at IS NULL 表示版本从未被外部看见，可原地覆盖；非空则只能 fork。
const editingIsUnpublishedDraft = computed(() => {
  const row = (detail.value?.versions ?? []).find((v) => v.version === manifestVersion.value)
  return row != null && row.ever_released_at == null
})

const editMode = ref(false)
const saveLoading = ref(false)
const editFormInitial = ref<string>('')  // 进入编辑时的快照（JSON 序列化），用于脏检查
const editForm = reactive<{
  system_prompt_code: string
  sqlCodes: string[]
  metricCodes: string[]
  methodCodes: string[]
  workflowCodes: string[]
  tableAcl: TableAclEntry[]
  change_summary: string
}>({
  system_prompt_code: '',
  sqlCodes: [],
  metricCodes: [],
  methodCodes: [],
  workflowCodes: [],
  tableAcl: [],
  change_summary: '',
})

const activeAssets = reactive<{
  sql: ContentListItem[]
  metric: ContentListItem[]
  method: ContentListItem[]
  systemPrompt: ContentListItem[]
  workflow: ContentListItem[]
}>({ sql: [], metric: [], method: [], systemPrompt: [], workflow: [] })

async function loadActiveAssets() {
  if (
    activeAssets.sql.length
    || activeAssets.metric.length
    || activeAssets.method.length
    || activeAssets.systemPrompt.length
    || activeAssets.workflow.length
  ) return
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

function nextVersion(): string {
  return suggestNextVersion((detail.value?.versions ?? []).map((v) => v.version))
}

function rowClassName({ row }: { row: { status: string } }) {
  return row.status === 'draft' ? 'row-draft' : ''
}

async function load() {
  loading.value = true
  try {
    detail.value = await rolePacksApi.get(code)
  } finally {
    loading.value = false
  }
}

async function openManifest(v: string) {
  manifestVersion.value = v
  manifest.value = null
  editMode.value = false
  manifestOpen.value = true
  manifestLoading.value = true
  try {
    manifest.value = await rolePacksApi.getManifest(code, v)
  } catch {
    manifestOpen.value = false
  } finally {
    manifestLoading.value = false
  }
}

function snapshotEditForm(): string {
  return JSON.stringify({
    sp: editForm.system_prompt_code,
    sql: editForm.sqlCodes,
    m: editForm.metricCodes,
    me: editForm.methodCodes,
    wf: editForm.workflowCodes,
    acl: editForm.tableAcl,
    cs: editForm.change_summary,
  })
}

async function startEdit() {
  const m = manifest.value
  if (!m) return
  editForm.system_prompt_code = m.system_prompt_code ?? ''
  editForm.sqlCodes = (m.sql_templates ?? []).map((t) => t.id)
  editForm.metricCodes = [...(m.metric_codes ?? [])]
  editForm.methodCodes = [...(m.method_codes ?? [])]
  editForm.workflowCodes = [...(m.workflow_codes ?? [])]
  editForm.tableAcl = (m.table_acl ?? []).map((e) => ({ ...e }))
  editForm.change_summary = ''
  editMode.value = true
  editFormInitial.value = snapshotEditForm()
  await loadActiveAssets()
}

async function onCancelEdit() {
  if (snapshotEditForm() !== editFormInitial.value) {
    const ok = await ElMessageBox.confirm('本次编辑尚未保存，离开后将丢失。', '放弃改动？', {
      confirmButtonText: '放弃改动',
      cancelButtonText: '继续编辑',
      type: 'warning',
    }).then(() => true, () => false)
    if (!ok) return
  }
  editMode.value = false
}

async function saveAsNewVersion() {
  let version: string
  try {
    const result = await ElMessageBox.prompt(
      '请输入新版本号：',
      '另存为新版本',
      {
        confirmButtonText: '确认创建',
        cancelButtonText: '取消',
        inputValue: nextVersion(),
        inputPlaceholder: '如 v2 / 2025.05.13',
        inputPattern: VERSION_RE,
        inputErrorMessage: '格式须为 YYYY.MM.DD.N（如 2026.05.13.1）',
      },
    )
    version = (result.value as string).trim()
  } catch {
    return
  }

  if (!editForm.system_prompt_code) {
    return ElMessage.error('system_prompt_code 必填')
  }

  saveLoading.value = true
  try {
    const res = await rolePacksApi.composeVersion(code, {
      version,
      system_prompt_code: editForm.system_prompt_code,
      sql_template_codes: [...editForm.sqlCodes],
      metric_codes: [...editForm.metricCodes],
      method_codes: [...editForm.methodCodes],
      workflow_codes: [...editForm.workflowCodes],
      table_acl: editForm.tableAcl.map((e) => ({ ...e })),
      change_summary: editForm.change_summary || null,
    })
    ElMessage.success(`新版本 ${version} 已创建（草稿）`)
    notifyWarnings(res.warnings, COMPOSE_WARNINGS_TITLE)
    manifestOpen.value = false
    editMode.value = false
    await load()
  } catch (e) {
    await handleAssetConflict(e as AxiosError, {
      metric: computed({ get: () => editForm.metricCodes, set: (v) => (editForm.metricCodes = v) }),
      method: computed({ get: () => editForm.methodCodes, set: (v) => (editForm.methodCodes = v) }),
      sql_template: computed({ get: () => editForm.sqlCodes, set: (v) => (editForm.sqlCodes = v) }),
      workflow: computed({ get: () => editForm.workflowCodes, set: (v) => (editForm.workflowCodes = v) }),
    })
  } finally {
    saveLoading.value = false
  }
}

async function saveInPlace() {
  const version = manifestVersion.value
  if (!version) return
  if (!editForm.system_prompt_code) {
    return ElMessage.error('system_prompt_code 必填')
  }
  saveLoading.value = true
  try {
    const res = await rolePacksApi.updateDraftVersion(code, version, {
      version,
      system_prompt_code: editForm.system_prompt_code,
      sql_template_codes: [...editForm.sqlCodes],
      metric_codes: [...editForm.metricCodes],
      method_codes: [...editForm.methodCodes],
      workflow_codes: [...editForm.workflowCodes],
      table_acl: editForm.tableAcl.map((e) => ({ ...e })),
      change_summary: editForm.change_summary || null,
    })
    ElMessage.success(`版本 ${version} 已更新`)
    notifyWarnings(res.warnings, COMPOSE_WARNINGS_TITLE)
    manifestOpen.value = false
    editMode.value = false
    await load()
  } catch (e) {
    await handleAssetConflict(e as AxiosError, {
      metric: computed({ get: () => editForm.metricCodes, set: (v) => (editForm.metricCodes = v) }),
      method: computed({ get: () => editForm.methodCodes, set: (v) => (editForm.methodCodes = v) }),
      sql_template: computed({ get: () => editForm.sqlCodes, set: (v) => (editForm.sqlCodes = v) }),
      workflow: computed({ get: () => editForm.workflowCodes, set: (v) => (editForm.workflowCodes = v) }),
    })
  } finally {
    saveLoading.value = false
  }
}

async function openPin(v: string) {
  pinVersion.value = v
  pinOpen.value = true
  pinLoading.value = true
  boundTokens.value = []
  pinSelection.value = []
  pinSelectionInitial.value = []
  pinFilter.value = ''
  try {
    const rows = await rolePacksApi.listBoundTokens(code)
    boundTokens.value = rows
    const initial = rows.filter((r) => r.pinned_version === v).map((r) => r.token_id)
    pinSelection.value = initial
    pinSelectionInitial.value = [...initial]
  } catch {
    pinOpen.value = false
  } finally {
    pinLoading.value = false
  }
}

function togglePin(tokenId: number, checked: boolean) {
  const set = new Set(pinSelection.value)
  if (checked) set.add(tokenId)
  else set.delete(tokenId)
  pinSelection.value = Array.from(set)
}

function toggleAll(checked: boolean) {
  const visibleIds = filteredBoundTokens.value.map((t) => t.token_id)
  const set = new Set(pinSelection.value)
  if (checked) visibleIds.forEach((id) => set.add(id))
  else visibleIds.forEach((id) => set.delete(id))
  pinSelection.value = Array.from(set)
}

async function confirmSubmitPin() {
  const { added, removed } = diffSummary.value
  if (added.length === 0 && removed.length === 0) {
    ElMessage.info('未做任何变更')
    return
  }
  const lines: string[] = []
  if (added.length) lines.push(`新增 pin（${added.length}）：${added.join(', ')}`)
  if (removed.length) lines.push(`移除 pin（${removed.length}）：${removed.join(', ')}`)
  if (pinSelection.value.length === 0) {
    lines.push('⚠ 提交后本版本将无任何 pin 用户')
  }
  const confirmed = await confirmDanger({
    title: '确认更新指派列表？',
    content: lines,
    confirmText: '保存指派',
    type: pinSelection.value.length === 0 ? 'danger' : 'warning',
    hint: 'pin 列表为全量替换：未勾选且原本 pin 在本版本的用户会被解除 pin。',
  })
  if (!confirmed) return
  pinSaving.value = true
  try {
    const res = await rolePacksApi.replaceAssignment(
      code,
      pinVersion.value,
      [...pinSelection.value],
    )
    ElMessage.success(`已更新（+${res.pinned} / -${res.unpinned} / 不变 ${res.unchanged}）`)
    pinOpen.value = false
    await load()
  } finally {
    pinSaving.value = false
  }
}

async function onArchiveClick() {
  const d = detail.value
  if (!d) return

  if (d.status === 'active') {
    return ElMessage.warning('角色包仍 active，请先把当前发布版本回退，把状态降到 draft 后再归档')
  }
  const released = d.versions.filter((v) => v.status === 'released')
  if (released.length) {
    return ElMessage.warning(`存在已发布版本（${released.map((v) => v.version).join(', ')}），请先回退后再归档`)
  }
  const pinned = d.versions.reduce((acc, v) => acc + (v.pinned_count ?? 0), 0)
  if (pinned > 0) {
    return ElMessage.warning(`仍有 ${pinned} 处 pin 指派，请先解除所有 token 绑定再归档`)
  }

  busy.value = true
  try {
    const ok = await deleteRolePackWithConfirm(d, {
      title: '归档角色包',
      content: [
        `即将把角色包「${d.name}」(${d.code}) 归档：状态置为 archived。`,
        '行数据、历史版本、ACL、反馈、审计均保留，可在归档列表中随时恢复。',
      ],
      confirmText: '确认归档',
    })
    if (ok) router.push('/role-packs')
  } finally {
    busy.value = false
  }
}

async function onRestoreClick() {
  const d = detail.value
  if (!d) return
  busy.value = true
  try {
    if (await restoreRolePackWithConfirm(d)) await load()
  } finally {
    busy.value = false
  }
}

async function onUnreleaseClick(version: string, pinnedCount: number) {
  const content: string[] = [
    `即将把版本 ${version} 从「发布中」下线为草稿，角色包状态会回落到 draft。`,
  ]
  if (pinnedCount > 0) {
    content.push(`该版本仍有 ${pinnedCount} 处 pin 指派，下线后 pin 关系保留（pin 解析与版本 status 无关）。`)
  }
  content.push('若需归档角色包，请在下线后再解除所有 token 绑定。')

  const confirmed = await confirmDanger({
    title: `下线 ${version}？`,
    content,
    confirmText: '确认下线',
    type: 'warning',
  })
  if (!confirmed) return
  try {
    await rolePacksApi.unrelease(code, version)
    ElMessage.success(`已下线 ${version}`)
    await load()
  } catch {
    // 拦截器已 toast
  }
}

async function onReleaseClick(version: string) {
  const currentReleased = detail.value?.versions.find((v) => v.status === 'released')
  const content: string[] = [`即将把版本 ${version} 设为「发布中」。`]
  if (currentReleased && currentReleased.version !== version) {
    content.push(`当前发布版本 ${currentReleased.version} 将自动回退为草稿。`)
  }
  content.push('所有未被 pin 的 token 在下次启动时会拉到该版本。')

  const confirmed = await confirmDanger({
    title: `确认发布 ${version}？`,
    content,
    confirmText: '设为发布中',
    type: 'warning',
  })
  if (!confirmed) return
  try {
    const res = await rolePacksApi.release(code, version)
    if (res.previous_released_version && res.previous_released_version !== version) {
      ElMessage.success(`已发布 ${version}，上一版本 ${res.previous_released_version} 已自动回退为草稿`)
    } else {
      ElMessage.success(`已发布 ${version}`)
    }
    await load()
  } catch {
    // 拦截器已 toast
  }
}

onMounted(() => {
  void load()
  void loadOperator()
})
</script>

<style scoped>
.manifest-pre {
  white-space: pre-wrap;
  word-break: break-all;
  font-size: 13px;
  line-height: 1.6;
  margin: 0;
  background: #f5f7fa;
  padding: 10px 12px;
  border-radius: 4px;
  max-height: 400px;
  overflow-y: auto;
}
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

<style>
.el-table .row-draft {
  background: #fafafa;
}
</style>
