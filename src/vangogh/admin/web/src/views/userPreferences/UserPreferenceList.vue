<template>
  <div class="page-toolbar">
    <div class="page-toolbar__title">
      <span class="page-toolbar__title-text">用户偏好</span>
      <el-tag size="small" type="info" round>共 {{ rows.length }}</el-tag>
      <el-tag size="small" type="warning" effect="plain" round>只读</el-tag>
    </div>
    <div class="page-toolbar__actions">
      <el-input
        v-model="filterQ"
        placeholder="按 user_label 搜索"
        clearable
        style="width: 220px"
        @change="load"
      />
      <el-select v-model="filterSync" placeholder="同步开关" clearable style="width: 140px" @change="load">
        <el-option label="开启" :value="true" />
        <el-option label="关闭" :value="false" />
      </el-select>
    </div>
  </div>

  <el-table :data="rows" border v-loading="loading">
    <el-table-column prop="user_label" label="user_label" width="180" />
    <el-table-column prop="version" label="version" width="90" />
    <el-table-column label="字节" width="100">
      <template #default="{ row }">{{ row.content_bytes }}</template>
    </el-table-column>
    <el-table-column prop="source_client" label="客户端" width="110" />
    <el-table-column label="同步" width="80">
      <template #default="{ row }">
        <el-tag size="small" :type="row.sync_enabled ? 'success' : 'info'">
          {{ row.sync_enabled ? '开启' : '关闭' }}
        </el-tag>
      </template>
    </el-table-column>
    <el-table-column label="更新时间" width="180">
      <template #default="{ row }">{{ formatDateTime(row.updated_at) }}</template>
    </el-table-column>
    <el-table-column label="操作" width="140" fixed="right">
      <template #default="{ row }">
        <el-button link type="primary" @click="openDetail(row)">查看原文</el-button>
      </template>
    </el-table-column>
    <template #empty>
      <span style="color: var(--ht-text-muted)">暂无用户偏好</span>
    </template>
  </el-table>

  <el-drawer
    v-model="drawerOpen"
    :title="drawerTitle"
    size="60%"
    direction="rtl"
    @closed="onDrawerClosed"
  >
    <div v-loading="drawerLoading">
      <div v-if="detail" style="margin-bottom: 12px">
        <el-descriptions :column="2" border size="small">
          <el-descriptions-item label="user_label">{{ detail.user_label }}</el-descriptions-item>
          <el-descriptions-item label="version">{{ detail.version }}</el-descriptions-item>
          <el-descriptions-item label="source_client">{{ detail.source_client }}</el-descriptions-item>
          <el-descriptions-item label="sync_enabled">
            {{ detail.sync_enabled ? '开启' : '关闭' }}
          </el-descriptions-item>
          <el-descriptions-item label="content_hash">
            <span style="font-family: monospace; font-size: 12px">{{ detail.content_hash }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="updated_at">{{ formatDateTime(detail.updated_at) }}</el-descriptions-item>
        </el-descriptions>
      </div>
      <el-tabs v-model="activeTab">
        <el-tab-pane label="当前内容" name="current">
          <pre class="pref-content">{{ detail?.content ?? '' }}</pre>
        </el-tab-pane>
        <el-tab-pane :label="`历史版本 (${revisions.length})`" name="revisions">
          <div style="margin-bottom: 8px; display: flex; gap: 8px; align-items: center">
            <el-button
              size="small"
              type="primary"
              :disabled="diffSelection.length !== 2"
              @click="openDiff"
            >
              对比所选两版
            </el-button>
            <span style="color: var(--ht-text-muted); font-size: 12px">
              {{ diffSelection.length === 0 ? '勾选任意两版进行 diff' : `已选 ${diffSelection.length}/2` }}
            </span>
          </div>
          <el-table
            :data="revisions"
            border
            size="small"
            v-loading="revisionsLoading"
            @selection-change="onRevisionSelectionChange"
          >
            <el-table-column
              type="selection"
              width="40"
              :selectable="canSelectRevision"
            />
            <el-table-column prop="version" label="version" width="80" />
            <el-table-column prop="source_client" label="客户端" width="110" />
            <el-table-column label="字节" width="100">
              <template #default="{ row }">{{ row.content_bytes }}</template>
            </el-table-column>
            <el-table-column label="hash">
              <template #default="{ row }">
                <span style="font-family: monospace; font-size: 12px">
                  {{ row.content_hash.slice(0, 12) }}…
                </span>
              </template>
            </el-table-column>
            <el-table-column label="时间" width="170">
              <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
            </el-table-column>
            <el-table-column label="操作" width="100">
              <template #default="{ row }">
                <el-button link type="primary" @click="openRevision(row.id)">查看</el-button>
              </template>
            </el-table-column>
          </el-table>
        </el-tab-pane>
      </el-tabs>
    </div>
  </el-drawer>

  <el-dialog v-model="revisionDialogOpen" title="历史快照" width="60%">
    <pre class="pref-content">{{ revisionDetail?.content ?? '' }}</pre>
    <template #footer>
      <el-button @click="revisionDialogOpen = false">关闭</el-button>
    </template>
  </el-dialog>

  <el-dialog
    v-model="diffDialogOpen"
    :title="diffTitle"
    width="70%"
    @closed="diffResult = null"
  >
    <div v-loading="diffLoading">
      <pre v-if="diffResult" class="pref-diff" v-html="renderDiff(diffResult.unified_diff)" />
      <div v-else style="color: var(--ht-text-muted)">无差异或加载中…</div>
    </div>
    <template #footer>
      <el-button @click="diffDialogOpen = false">关闭</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import {
  userPreferencesApi,
  type UserPreferenceSummary,
  type UserPreferenceDetail,
  type UserPreferenceRevisionItem,
  type UserPreferenceRevisionDetail,
  type UserPreferenceDiff,
} from '../../api/userPreferences'
import { formatDateTime } from '../../utils/format'

const rows = ref<UserPreferenceSummary[]>([])
const loading = ref(false)
const filterQ = ref('')
const filterSync = ref<boolean | undefined>(undefined)

const drawerOpen = ref(false)
const drawerLoading = ref(false)
const drawerTitle = ref('')
const detail = ref<UserPreferenceDetail | null>(null)
const activeTab = ref<'current' | 'revisions'>('current')

const revisions = ref<UserPreferenceRevisionItem[]>([])
const revisionsLoading = ref(false)
const revisionDialogOpen = ref(false)
const revisionDetail = ref<UserPreferenceRevisionDetail | null>(null)

const diffSelection = ref<UserPreferenceRevisionItem[]>([])
const diffDialogOpen = ref(false)
const diffLoading = ref(false)
const diffResult = ref<UserPreferenceDiff | null>(null)
const diffTitle = computed(() =>
  diffResult.value
    ? `Diff: ${diffResult.value.from_label} → ${diffResult.value.to_label}`
    : 'Diff',
)

function onRevisionSelectionChange(rows: UserPreferenceRevisionItem[]) {
  diffSelection.value = rows
}

function canSelectRevision(_row: UserPreferenceRevisionItem): boolean {
  // 已选 2 项后禁掉其余 — el-table selectable 由 row 判定，必须基于当前选中列表反推
  return diffSelection.value.length < 2 || diffSelection.value.includes(_row)
}

async function openDiff() {
  if (diffSelection.value.length !== 2 || !detail.value) return
  const [a, b] = [...diffSelection.value].sort((x, y) => x.version - y.version)
  diffDialogOpen.value = true
  diffLoading.value = true
  try {
    diffResult.value = await userPreferencesApi.diff(
      detail.value.token_id,
      a.version,
      b.version,
    )
  } catch {
    diffResult.value = null
  } finally {
    diffLoading.value = false
  }
}

function escapeHtml(s: string): string {
  return s
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
}

function renderDiff(text: string): string {
  if (!text) return '<span style="color:#909399">两版内容相同，无差异</span>'
  return text
    .split('\n')
    .map((line) => {
      const safe = escapeHtml(line)
      if (line.startsWith('+++') || line.startsWith('---')) {
        return `<span class="diff-header">${safe}</span>`
      }
      if (line.startsWith('@@')) {
        return `<span class="diff-hunk">${safe}</span>`
      }
      if (line.startsWith('+')) {
        return `<span class="diff-add">${safe}</span>`
      }
      if (line.startsWith('-')) {
        return `<span class="diff-del">${safe}</span>`
      }
      return safe
    })
    .join('\n')
}

async function load() {
  loading.value = true
  try {
    rows.value = await userPreferencesApi.list({
      q: filterQ.value || undefined,
      sync_enabled: filterSync.value,
    })
  } finally {
    loading.value = false
  }
}

async function openDetail(row: UserPreferenceSummary) {
  drawerOpen.value = true
  drawerTitle.value = `${row.user_label ?? `token#${row.token_id}`} · v${row.version}`
  drawerLoading.value = true
  activeTab.value = 'current'
  try {
    detail.value = await userPreferencesApi.get(row.token_id)
    revisionsLoading.value = true
    try {
      revisions.value = await userPreferencesApi.listRevisions(row.token_id)
    } finally {
      revisionsLoading.value = false
    }
  } catch {
    ElMessage.error('加载失败')
    drawerOpen.value = false
  } finally {
    drawerLoading.value = false
  }
}

async function openRevision(revisionId: number) {
  if (!detail.value) return
  try {
    revisionDetail.value = await userPreferencesApi.getRevision(detail.value.token_id, revisionId)
    revisionDialogOpen.value = true
  } catch {
    ElMessage.error('加载历史失败')
  }
}

function onDrawerClosed() {
  detail.value = null
  revisions.value = []
  diffSelection.value = []
  diffResult.value = null
}

onMounted(load)
</script>

<style scoped>
.pref-content {
  background: var(--el-fill-color-light, #fafafa);
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  border-radius: 4px;
  padding: 12px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 60vh;
  overflow: auto;
}

.pref-diff {
  background: var(--el-fill-color-light, #fafafa);
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  border-radius: 4px;
  padding: 12px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  white-space: pre;
  overflow: auto;
  max-height: 70vh;
  line-height: 1.45;
}

.pref-diff :deep(.diff-add) {
  background: rgba(46, 160, 67, 0.15);
  display: inline-block;
  width: 100%;
}
.pref-diff :deep(.diff-del) {
  background: rgba(248, 81, 73, 0.15);
  display: inline-block;
  width: 100%;
}
.pref-diff :deep(.diff-header) {
  color: #909399;
  display: inline-block;
  width: 100%;
}
.pref-diff :deep(.diff-hunk) {
  color: #409eff;
  display: inline-block;
  width: 100%;
}
</style>
