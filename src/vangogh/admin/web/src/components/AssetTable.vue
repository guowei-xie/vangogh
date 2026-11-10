<template>
  <div class="page-toolbar">
    <div class="page-toolbar__title">
      <span class="page-toolbar__title-text">{{ title }}</span>
      <el-tag v-if="archived" size="small" type="info" effect="dark" round>已归档</el-tag>
      <el-tag size="small" type="info" round>{{ totalLabel }}</el-tag>
      <el-tag
        v-if="lv.isFiltering.value"
        size="small"
        type="warning"
        round
        closable
        @close="resetAllFilters"
      >
        已筛选
      </el-tag>
    </div>
    <div class="page-toolbar__actions">
      <el-input
        v-model="lv.keyword.value"
        placeholder="搜索 code / 名称"
        clearable
        :prefix-icon="Search"
        style="width: 240px"
      />
      <el-popover trigger="click" :width="220" placement="bottom-end">
        <template #reference>
          <el-button :icon="Operation" plain>列设置</el-button>
        </template>
        <div class="cols">
          <el-checkbox
            v-for="c in columnOptions"
            :key="c.key"
            :model-value="cv.isVisible(c.key)"
            :disabled="!!c.locked"
            @change="(v: any) => cv.toggle(c.key, !!v)"
          >
            {{ c.label }}
          </el-checkbox>
          <div style="text-align: right; margin-top: 8px">
            <el-button link size="small" @click="cv.reset()">恢复默认</el-button>
          </div>
        </div>
      </el-popover>
      <el-button :icon="Refresh" @click="reload">刷新</el-button>
      <el-button
        v-if="!archived"
        :icon="Box"
        plain
        @click="$emit('go-archived')"
      >
        归档 {{ (archivedCount ?? 0) > 0 ? `(${archivedCount})` : '' }}
      </el-button>
      <el-button v-if="!archived" type="primary" :icon="Plus" @click="$emit('create')">新建</el-button>
      <el-button v-else plain @click="$emit('go-active')">返回在用</el-button>
    </div>
  </div>

  <el-table
    ref="tableRef"
    :data="visibleRows"
    v-loading="loading"
    border
    @selection-change="onSelectionChange"
    @sort-change="lv.onSortChange"
  >
    <el-table-column type="selection" width="44" />
    <el-table-column
      v-if="cv.isVisible('id')"
      prop="id"
      label="ID"
      width="80"
      sortable="custom"
    />
    <el-table-column
      v-if="cv.isVisible('code')"
      prop="code"
      label="code"
      width="200"
      sortable="custom"
      show-overflow-tooltip
    />
    <el-table-column
      v-if="cv.isVisible('name')"
      prop="name"
      label="名称"
      sortable="custom"
      show-overflow-tooltip
    />
    <el-table-column
      v-if="archived && cv.isVisible('enabled')"
      label="启用"
      width="100"
      align="center"
      prop="enabled"
      sortable="custom"
    >
      <template #default="{ row }">
        <StatusTag
          :status="row.enabled ? 'enabled' : 'disabled'"
          kind="asset"
          variant="dot"
        />
      </template>
    </el-table-column>
    <el-table-column
      v-if="cv.isVisible('active_refs')"
      label="生效中引用"
      min-width="260"
    >
      <template #default="{ row }">
        <ActiveRefTags :refs="row.active_refs" />
      </template>
    </el-table-column>
    <el-table-column label="操作" width="220" fixed="right">
      <template #default="{ row }">
        <el-button link type="primary" @click="$emit('detail', row.id)">
          详情
        </el-button>
        <el-button
          v-if="!archived"
          link
          type="danger"
          @click="onToggleClick(row)"
        >
          停用
        </el-button>
        <el-button v-else link type="primary" @click="onToggleClick(row)">
          恢复
        </el-button>
      </template>
    </el-table-column>
    <template #empty>
      <el-empty :description="emptyHint" :image-size="80">
        <el-button
          v-if="lv.isFiltering.value"
          link
          @click="resetAllFilters"
        >
          清除筛选
        </el-button>
      </el-empty>
    </template>
  </el-table>

  <BatchBar :count="selected.length" @clear="clearSelection">
    <el-button v-if="archived" size="small" @click="bulkEnable" :disabled="!props.enable">批量恢复</el-button>
    <el-button v-else size="small" type="danger" @click="bulkDisable" :disabled="!props.disable">
      批量停用
    </el-button>
    <el-button size="small" @click="exportSelectedCsv">导出 CSV</el-button>
    <template #pager>
      <el-pagination
        v-model:current-page="page"
        v-model:page-size="pageSize"
        :total="lv.displayRows.value.length"
        :page-sizes="[20, 50, 100]"
        layout="total, sizes, prev, pager, next"
        background
      />
    </template>
  </BatchBar>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import {
  Box,
  Operation,
  Plus,
  Refresh,
  Search,
} from '@element-plus/icons-vue'
import { confirmDanger } from '../utils/confirmDanger'
import { useClientPagination } from '../composables/useClientPagination'
import {
  useListView,
  useColumnVisibility,
  exportCsv,
  type ColumnOption,
} from '../composables/useListView'
import StatusTag from './StatusTag.vue'
import BatchBar from './BatchBar.vue'
import { useTableSelection } from '../composables/useTableSelection'
import ActiveRefTags from './ActiveRefTags.vue'
import type { ContentListItem, DependentWorkflow } from '../api/content'

const props = defineProps<{
  title: string
  loader: () => Promise<ContentListItem[]>
  enable: (id: number) => Promise<unknown>
  disable: (id: number) => Promise<unknown>
  /** 可选：停用前查哪些启用中的工作流在 contract 里声明依赖它（方法 / 指标传入），用于确认文案 */
  dependents?: (codes: string[]) => Promise<Record<string, DependentWorkflow[]>>
  /** 稳定标识，用作列设置 localStorage key；不传则回退到 title（有改名重置风险）。 */
  storageKey?: string
  /** archived 模式：列表只展示已停用项，操作变为"恢复"；隐藏新建按钮。 */
  archived?: boolean
  /** 顶部"归档 (N)"标记展示用，由父级（在 active 模式时）传入；archived 模式忽略。 */
  archivedCount?: number
}>()
defineEmits<{
  (e: 'create'): void
  (e: 'detail', id: number): void
  (e: 'go-archived'): void
  (e: 'go-active'): void
}>()

const rows = ref<ContentListItem[]>([])
const loading = ref(false)

const lv = useListView(rows, {
  searchAccessor: (r) => `${r.code} ${r.name}`,
  defaultSort: { by: 'id', order: 'desc' },
  onReset: () => {
    page.value = 1
  },
})

// 同一组件同时承载 active 与 archived 两条路由，Vue Router 复用实例 ⇒ onMounted 不会再触发。
// 显式 watch archived 切换：清掉与前一数据集相关的本地状态后重拉。
watch(() => props.archived, () => {
  clearSelection()
  void reload()
})

const { page, pageSize, visibleRows } = useClientPagination(lv.displayRows)

const columns: ColumnOption[] = [
  { key: 'id', label: 'ID', default: true },
  { key: 'code', label: 'code', default: true },
  { key: 'name', label: '名称', default: true },
  { key: 'enabled', label: '启用状态', default: true },
  { key: 'active_refs', label: '生效中引用', default: true },
]
const cv = useColumnVisibility(`vangogh.cols.${props.storageKey ?? props.title}`, columns)
// 在用页只有启用项，「启用」列恒为启用、没有信息量：只在归档页提供
const columnOptions = computed(() =>
  props.archived ? columns : columns.filter((c) => c.key !== 'enabled'),
)

const totalLabel = computed(() => {
  const total = rows.value.length
  const shown = lv.displayRows.value.length
  return shown === total ? `共 ${total}` : `${shown} / ${total}`
})
const emptyHint = computed(() =>
  lv.isFiltering.value
    ? '没有匹配的资产'
    : props.archived
      ? '归档目录为空'
      : '暂无数据',
)

async function reload() {
  loading.value = true
  try {
    rows.value = await props.loader()
    page.value = 1
  } finally {
    loading.value = false
  }
}

function resetAllFilters() {
  lv.reset()
}

const { tableRef, selected, onSelectionChange, clearSelection } =
  useTableSelection<ContentListItem>()

const DISABLE_NOTE = '停用后不可被新角色包版本引用；已发布版本继续使用其 manifest 快照。'

/** 停用确认文案：附上仍声明依赖它的启用中工作流（查不到时不挡停用，只少一行提示） */
async function disableConfirmLines(targets: ContentListItem[]): Promise<string[]> {
  if (!props.dependents) return [DISABLE_NOTE]
  let byCode: Record<string, DependentWorkflow[]>
  try {
    byCode = await props.dependents(targets.map((r) => r.code))
  } catch {
    return [DISABLE_NOTE]
  }
  const lines = targets.flatMap((r) => {
    const wfs = (byCode[r.code] ?? []).filter((w) => w.enabled)
    if (!wfs.length) return []
    const names = wfs.map((w) => `${w.name}（${w.code}）`).join('、')
    return [targets.length > 1 ? `${r.code} 被依赖：${names}` : `以下工作流声明依赖它：${names}`]
  })
  return lines.length ? [DISABLE_NOTE, ...lines, '停用后这些工作流保存时会收到告警，请同步调整。'] : [DISABLE_NOTE]
}

async function onToggleClick(row: ContentListItem) {
  if (row.enabled) {
    const ok = await confirmDanger({
      title: `停用 ${row.code}？`,
      content: await disableConfirmLines([row]),
      confirmText: '停用',
    })
    if (!ok) return
  }
  const action = row.enabled ? props.disable : props.enable
  const verb = row.enabled ? '停用' : '启用'
  try {
    await action(row.id)
    ElMessage.success(`已${verb}`)
    await reload()
  } catch {
    // 拦截器已 toast
  }
}

async function runBulk(
  targets: ContentListItem[],
  action: (id: number) => Promise<unknown>,
  verb: '启用' | '停用',
) {
  const results = await Promise.allSettled(targets.map((r) => action(r.id)))
  const failed = results.filter((x) => x.status === 'rejected').length
  const ok = results.length - failed
  if (failed === 0) {
    ElMessage.success(`已${verb} ${ok} 项`)
  } else if (ok === 0) {
    ElMessage.error(`${verb}失败 ${failed} 项`)
  } else {
    ElMessage.warning(`${verb}成功 ${ok} 项，失败 ${failed} 项`)
  }
  clearSelection()
  await reload()
}

async function bulkEnable() {
  const targets = selected.value.filter((r) => !r.enabled)
  if (targets.length === 0) {
    ElMessage.info('选中项已全部启用')
    return
  }
  await runBulk(targets, props.enable, '启用')
}

async function bulkDisable() {
  const targets = selected.value.filter((r) => r.enabled)
  if (targets.length === 0) {
    ElMessage.info('选中项已全部停用')
    return
  }
  const ok = await confirmDanger({
    title: `批量停用 ${targets.length} 项？`,
    content: await disableConfirmLines(targets),
    confirmText: '全部停用',
  })
  if (!ok) return
  await runBulk(targets, props.disable, '停用')
}

function exportSelectedCsv() {
  const list = selected.value.length > 0 ? selected.value : lv.displayRows.value
  if (list.length === 0) {
    ElMessage.warning('没有可导出的行')
    return
  }
  exportCsv(`${props.title}-${new Date().toISOString().slice(0, 10)}.csv`, list, [
    { header: 'ID', value: (r) => r.id },
    { header: 'code', value: (r) => r.code },
    { header: '名称', value: (r) => r.name },
    ...(props.archived
      ? [{ header: '启用', value: (r: ContentListItem) => (r.enabled ? '是' : '否') }]
      : []),
    {
      header: '生效中引用',
      value: (r) =>
        (r.active_refs || []).map((x) => `${x.role_pack_code}@${x.version}`).join('; '),
    },
  ])
}

defineExpose({ reload })
onMounted(reload)
</script>

<style scoped>
.cols {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
</style>
