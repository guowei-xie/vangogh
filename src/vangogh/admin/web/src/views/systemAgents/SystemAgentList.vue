<template>
  <div class="page-toolbar">
    <div class="page-toolbar__title">
      <span class="page-toolbar__title-text">全局 Agent</span>
      <el-tag v-if="archived" size="small" type="info" effect="dark" round>已归档</el-tag>
      <el-tag size="small" type="info" round>共 {{ rows.length }}</el-tag>
    </div>
    <div class="page-toolbar__actions">
      <el-button
        v-if="!archived"
        plain
        @click="$router.push('/system-agents/archived')"
      >
        归档 {{ archivedCount > 0 ? `(${archivedCount})` : '' }}
      </el-button>
      <el-button v-else plain @click="$router.push('/system-agents')">返回在用</el-button>
      <el-button v-if="!archived" type="primary" @click="openCreate">+ 新建 draft</el-button>
    </div>
  </div>

  <el-table :data="rows" border v-loading="loading">
    <el-table-column prop="name" label="name" width="180" />
    <el-table-column prop="version" label="version" width="140" />
    <el-table-column label="状态" width="100">
      <template #default="{ row }">
        <StatusTag :status="row.status" kind="system_agent" />
      </template>
    </el-table-column>
    <el-table-column prop="change_summary" label="变更摘要" show-overflow-tooltip />
    <el-table-column prop="updated_by_display" label="发布人" width="120" />
    <el-table-column label="更新时间" width="170">
      <template #default="{ row }">{{ formatDateTime(row.updated_at) }}</template>
    </el-table-column>
    <el-table-column label="操作" width="260" fixed="right">
      <template #default="{ row }">
        <el-button link type="primary" @click="openEdit(row)">查看 / 编辑</el-button>
        <el-button
          v-if="!archived && row.status === 'draft'"
          link
          type="success"
          @click="onReleaseClick(row)"
        >
          发布
        </el-button>
        <el-button
          v-if="!archived && row.status !== 'archived'"
          link
          type="danger"
          @click="onArchiveClick(row)"
        >
          归档
        </el-button>
        <el-button v-if="archived" link type="primary" @click="onRestoreClick(row)">
          恢复
        </el-button>
      </template>
    </el-table-column>
    <template #empty>
      <span style="color: var(--ht-text-muted)">
        {{ archived ? '归档目录为空' : '暂无全局 Agent' }}
      </span>
    </template>
  </el-table>

  <el-drawer
    v-model="drawerOpen"
    :title="drawerTitle"
    size="60%"
    direction="rtl"
    @closed="onDrawerClosed"
  >
    <el-form label-position="top" v-loading="drawerLoading">
      <el-form-item label="name" required>
        <el-input v-model="form.name" :disabled="mode === 'edit'" placeholder="如 data-collector" />
      </el-form-item>
      <el-form-item label="version" required>
        <el-input v-model="form.version" :disabled="mode === 'edit'" placeholder="如 v1 / 2026.05.15.1" />
      </el-form-item>
      <el-form-item label="content_md" required>
        <el-input
          v-model="form.content_md"
          type="textarea"
          :rows="22"
          :readonly="mode === 'edit' && currentStatus !== 'draft'"
          placeholder="Markdown 内容（含 frontmatter）"
        />
        <div v-if="mode === 'edit' && currentStatus !== 'draft'" style="color: #909399; font-size: 12px">
          当前状态={{ currentStatus }}，只读。如需调整请新建 draft。
        </div>
      </el-form-item>
      <el-form-item label="change_summary">
        <el-input
          v-model="form.change_summary"
          type="textarea"
          :rows="2"
          :readonly="mode === 'edit' && currentStatus !== 'draft'"
          placeholder="本次变更摘要"
        />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="drawerOpen = false">关闭</el-button>
      <el-button
        v-if="canSave"
        type="primary"
        :loading="saving"
        @click="submit"
      >
        {{ mode === 'create' ? '创建 draft' : '保存修改' }}
      </el-button>
    </template>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  systemAgentsApi,
  type SystemAgentListItem,
} from '../../api/systemAgents'
import StatusTag from '../../components/StatusTag.vue'
import { formatDateTime } from '../../utils/format'
import { confirmDanger } from '../../utils/confirmDanger'

const props = defineProps<{ archived?: boolean }>()

const rows = ref<SystemAgentListItem[]>([])
const loading = ref(false)
const archivedCount = ref(0)

const drawerOpen = ref(false)
const drawerLoading = ref(false)
const saving = ref(false)
const mode = ref<'create' | 'edit'>('create')
const editingId = ref<number | null>(null)
const currentStatus = ref<string>('draft')

const form = reactive({
  name: '',
  version: '',
  content_md: '',
  change_summary: '',
})

const drawerTitle = computed(() =>
  mode.value === 'create'
    ? '新建全局 Agent draft'
    : `${form.name}:${form.version}（${currentStatus.value}）`,
)

const canSave = computed(
  () => mode.value === 'create' || currentStatus.value === 'draft',
)

async function load() {
  loading.value = true
  try {
    rows.value = await systemAgentsApi.list({
      archived: props.archived ? true : undefined,
    })
    if (!props.archived) {
      try {
        const archivedRows = await systemAgentsApi.list({ archived: true })
        archivedCount.value = archivedRows.length
      } catch {
        archivedCount.value = 0
      }
    }
  } finally {
    loading.value = false
  }
}

function resetForm() {
  form.name = ''
  form.version = ''
  form.content_md = ''
  form.change_summary = ''
}

function openCreate() {
  mode.value = 'create'
  editingId.value = null
  currentStatus.value = 'draft'
  resetForm()
  drawerOpen.value = true
}

async function openEdit(row: SystemAgentListItem) {
  mode.value = 'edit'
  editingId.value = row.id
  currentStatus.value = row.status
  drawerOpen.value = true
  drawerLoading.value = true
  try {
    const detail = await systemAgentsApi.get(row.id)
    form.name = detail.name
    form.version = detail.version
    form.content_md = detail.content_md
    form.change_summary = detail.change_summary ?? ''
  } catch {
    ElMessage.error('加载失败')
    drawerOpen.value = false
  } finally {
    drawerLoading.value = false
  }
}

function onDrawerClosed() {
  resetForm()
  editingId.value = null
}

async function submit() {
  if (!form.name || !form.version || !form.content_md) {
    return ElMessage.warning('name / version / content_md 必填')
  }
  saving.value = true
  try {
    if (mode.value === 'create') {
      await systemAgentsApi.create({
        name: form.name.trim(),
        version: form.version.trim(),
        content_md: form.content_md,
        change_summary: form.change_summary || null,
      })
      ElMessage.success('draft 已创建')
    } else if (editingId.value != null) {
      await systemAgentsApi.patch(editingId.value, {
        content_md: form.content_md,
        change_summary: form.change_summary || null,
      })
      ElMessage.success('已保存')
    }
    drawerOpen.value = false
    await load()
  } finally {
    saving.value = false
  }
}

async function onReleaseClick(row: SystemAgentListItem) {
  const ok = await confirmDanger({
    title: `发布 ${row.name}:${row.version}？`,
    content: '同 name 的当前 active 版本会被自动归档；客户端下次启动按 checksum 拉取新内容。',
    confirmText: '发布',
    type: 'warning',
  })
  if (!ok) return
  try {
    await systemAgentsApi.release(row.id)
    ElMessage.success(`${row.name}:${row.version} 已发布`)
    await load()
  } catch {
    // 拦截器已 toast
  }
}

async function onArchiveClick(row: SystemAgentListItem) {
  const ok = await confirmDanger({
    title: `归档 ${row.name}:${row.version}？`,
    content: '归档后该版本不再被插件拉取；客户端将继续使用当前 active 版本。',
    confirmText: '归档',
  })
  if (!ok) return
  try {
    await systemAgentsApi.archive(row.id)
    ElMessage.success('已归档')
    await load()
  } catch {
    // 拦截器已 toast
  }
}

async function onRestoreClick(row: SystemAgentListItem) {
  try {
    await ElMessageBox.confirm(
      `将「${row.name}:${row.version}」从归档恢复为 draft 状态。需重新走 release 才会被插件拉取。`,
      '恢复 Agent',
      { confirmButtonText: '恢复', cancelButtonText: '取消', type: 'info' },
    )
  } catch {
    return
  }
  await systemAgentsApi.restore(row.id)
  ElMessage.success('已恢复为 draft')
  await load()
}

watch(() => props.archived, () => load())
onMounted(load)
</script>

<style scoped>
</style>
