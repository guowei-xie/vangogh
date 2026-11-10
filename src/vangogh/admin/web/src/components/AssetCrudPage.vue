<template>
  <AssetTable
    ref="tableRef"
    :title="title"
    :storage-key="storageKey"
    :archived="archived"
    :archived-count="archivedCount"
    :loader="loader"
    :enable="api.enable"
    :disable="api.disable"
    :dependents="api.dependents"
    @create="openCreate"
    @detail="openDetail"
    @go-archived="onGoArchived"
    @go-active="onGoActive"
  />

  <el-dialog v-model="open" :title="createTitle" :width="createWidth">
    <el-form label-position="top">
      <slot name="create-form" :form="form" />
    </el-form>
    <template #footer>
      <el-button @click="open = false">取消</el-button>
      <el-button type="primary" @click="submit">提交</el-button>
    </template>
  </el-dialog>

  <el-drawer
    v-model="detailOpen"
    :title="detail ? `${detailTitlePrefix} — ${detail.code}` : detailTitlePrefix"
    :size="drawerSize"
    direction="rtl"
  >
    <div v-if="detailLoading" style="text-align: center; padding: 40px">加载中...</div>
    <template v-else-if="detail">
      <el-descriptions border :column="2" style="margin-bottom: 16px">
        <el-descriptions-item label="启用状态">
          <el-tag :type="detail.enabled ? 'success' : 'info'">
            {{ detail.enabled ? '启用' : '停用' }}
          </el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="content_hash">
          <code style="font-size: 11px">{{ detail.content_hash.slice(0, 12) }}…</code>
        </el-descriptions-item>
      </el-descriptions>

      <div style="text-align: right; margin-bottom: 12px">
        <el-button v-if="!editMode" @click="enterEdit">编辑</el-button>
        <template v-else>
          <el-button @click="editMode = false">取消</el-button>
          <el-button type="primary" :loading="saving" @click="saveEdit">保存</el-button>
        </template>
      </div>

      <template v-if="!editMode">
        <el-descriptions border :column="1">
          <slot name="detail-view" :detail="detail" />
        </el-descriptions>
      </template>

      <el-form v-else label-position="top" style="margin-top: 8px">
        <slot name="detail-edit" :form="editForm" :detail="detail" />
      </el-form>

      <el-divider>引用情况</el-divider>
      <AssetReferencesTable :references="detail.references" @navigate="goRolePack" />

      <template v-if="dependentWorkflows.length">
        <el-divider>被工作流依赖</el-divider>
        <el-table :data="dependentWorkflows" border size="small">
          <el-table-column prop="code" label="工作流" />
          <el-table-column prop="name" label="名称" />
          <el-table-column label="" width="80">
            <template #default="{ row }">
              <el-button link type="primary" @click="goWorkflow(row.id)">查看</el-button>
            </template>
          </el-table-column>
        </el-table>
      </template>
    </template>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import AssetTable from './AssetTable.vue'
import AssetReferencesTable from './AssetReferencesTable.vue'
import type { DependentWorkflow } from '../api/content'
import { REF_WARNINGS_TITLE, notifyWarnings } from '../utils/assetWarnings'

/** 资产详情通用形状：保证 code / enabled / content_hash / references 字段存在；
 * 各 view 自己提供更窄的 TDetail（如 MetricDetail），由父级回调消费。
 * 用 ``any`` 让槽位 scope 直接访问资产专属字段，不必每个视图再 cast。
 */
/* eslint-disable @typescript-eslint/no-explicit-any */
export interface AssetDetailBase {
  id: number
  code: string
  enabled: boolean
  content_hash: string
  references: any[]
  [k: string]: any
}

/* 父级控制实际形状；用 any 让 prop 兼容任意更窄的 TDetail / TCreate / TPatch。
 * 这是 Vue 3 + 工厂插槽场景下避免泛型嵌套地狱的常规做法。 */
interface AssetApi {
  list: (opts?: { archived?: boolean }) => Promise<any>
  enable: (id: number) => Promise<any>
  disable: (id: number) => Promise<any>
  get: (id: number) => Promise<any>
  create: (req: any) => Promise<any>
  patch: (id: number, req: any) => Promise<any>
  dependents?: (codes: string[]) => Promise<Record<string, DependentWorkflow[]>>
}

const props = defineProps<{
  /** AssetTable 标题（如 "指标定义"） */
  title: string
  /** 列设置存储键（稳定 id，如 'metric'）；不传则回退 title。 */
  storageKey?: string
  /** 新建弹窗标题 + 宽度 */
  createTitle: string
  createWidth?: number | string
  /** 详情抽屉标题前缀 + 大小（如 "指标详情" + "50%"） */
  detailTitlePrefix: string
  drawerSize?: string

  /** API bundle，需暴露 list/enable/disable/get/create/patch */
  api: AssetApi

  /** 新建/编辑表单的转换钩子。父级用这四个回调拼装 payload。 */
  formInit: () => Record<string, any>
  formToCreate: (form: Record<string, any>) => any
  detailToEdit: (detail: any) => Record<string, any>
  editToPatch: (form: Record<string, any>) => any

  /** 可选：客户端校验，返回错误信息则中止提交。 */
  validateCreate?: (form: Record<string, any>) => string | null
  validatePatch?: (form: Record<string, any>) => string | null

  /** 归档模式：列表只看已停用项，操作为"恢复"。由路由 meta 注入。 */
  archived?: boolean
  /** 在用页跳归档页 / 归档页返回在用页的目标路径。父级（视图）传入。 */
  activePath?: string
  archivedPath?: string
}>()
/* eslint-enable @typescript-eslint/no-explicit-any */

const createWidth = props.createWidth ?? 520
const drawerSize = props.drawerSize ?? '50%'

const router = useRouter()
const route = useRoute()

const archivedCount = ref(0)

async function refreshArchivedCount() {
  // 顶部"归档 (N)"角标：在 active 模式时单独再拉一次 archived 列表。失败静默——超出主流程。
  if (props.archived) return
  try {
    const list = await props.api.list({ archived: true })
    archivedCount.value = Array.isArray(list) ? list.length : 0
  } catch {
    archivedCount.value = 0
  }
}

// 每次列表刷新（含 disable/restore 后的 reload）顺带刷一次归档计数，保证角标不滞后。
async function loader() {
  const result = await props.api.list({ archived: props.archived ? true : undefined })
  void refreshArchivedCount()
  return result
}

function onGoArchived() {
  if (props.archivedPath) void router.push(props.archivedPath)
}

function onGoActive() {
  if (props.activePath) void router.push(props.activePath)
}
const tableRef = ref<InstanceType<typeof AssetTable> | null>(null)

const open = ref(false)
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const form = reactive<Record<string, any>>({ ...props.formInit() })

function openCreate() {
  // 不替换引用，而是清键再回填，保持子组件 v-model 绑定
  for (const k of Object.keys(form)) delete form[k]
  Object.assign(form, props.formInit())
  open.value = true
}

async function submit() {
  const err = props.validateCreate?.(form)
  if (err) {
    ElMessage.warning(err)
    return
  }
  const payload = props.formToCreate(form)
  if (payload == null) return
  const res = await props.api.create(payload)
  ElMessage.success('已创建')
  notifyWarnings(res?.warnings, REF_WARNINGS_TITLE)
  open.value = false
  await tableRef.value?.reload()
}

const detailOpen = ref(false)
const detailLoading = ref(false)
const detail = ref<AssetDetailBase | null>(null)
const editMode = ref(false)
// 已停用的工作流不展示
const dependentWorkflows = computed<DependentWorkflow[]>(() =>
  (detail.value?.dependent_workflows ?? []).filter((w: DependentWorkflow) => w.enabled),
)
const saving = ref(false)
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const editForm = reactive<Record<string, any>>({})

async function openDetail(id: number) {
  detailOpen.value = true
  detailLoading.value = true
  detail.value = null
  editMode.value = false
  try {
    detail.value = await props.api.get(id)
  } catch {
    ElMessage.error('加载详情失败')
    detailOpen.value = false
  } finally {
    detailLoading.value = false
  }
}

// 深链：?open=<id> 进页即打开该资产详情（资产全景图「去详情」跳转用）
onMounted(() => {
  const id = Number(route.query.open)
  if (Number.isInteger(id) && id > 0) void openDetail(id)
})
// 关抽屉即消费掉深链，免得刷新 / 前进后退时又弹出已关闭的详情
watch(detailOpen, (isOpen) => {
  if (isOpen || route.query.open === undefined) return
  const { open: _open, ...rest } = route.query
  void router.replace({ query: rest })
})

function enterEdit() {
  const d = detail.value
  if (!d) return
  for (const k of Object.keys(editForm)) delete editForm[k]
  Object.assign(editForm, props.detailToEdit(d))
  editMode.value = true
}

async function saveEdit() {
  if (!detail.value) return
  const err = props.validatePatch?.(editForm)
  if (err) {
    ElMessage.warning(err)
    return
  }
  const patch = props.editToPatch(editForm)
  if (patch == null) return
  saving.value = true
  try {
    const res = await props.api.patch(detail.value.id, patch)
    ElMessage.success('已保存')
    notifyWarnings(res?.warnings, REF_WARNINGS_TITLE)
    detail.value = await props.api.get(detail.value.id)
    editMode.value = false
    await tableRef.value?.reload()
  } finally {
    saving.value = false
  }
}

function goWorkflow(id: number) {
  // 不先关抽屉：关抽屉会触发上面的 ?open 清理 replace，可能与这次 push 竞争
  void router.push({ path: '/content/workflows', query: { open: String(id) } })
}

function goRolePack(code: string) {
  detailOpen.value = false
  void router.push(`/role-packs/${code}`)
}
</script>
