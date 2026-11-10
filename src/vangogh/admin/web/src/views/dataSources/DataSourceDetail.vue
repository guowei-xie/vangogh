<template>
  <div>
    <el-page-header :content="`远程数据源 — ${code}`" @back="$router.push('/data-sources')" />

    <el-row :gutter="16" style="margin-top: 16px">
      <el-col :span="10">
        <el-card shadow="never">
          <template #header>
            <div class="card-head">
              <span>远端状态（/me）</span>
              <el-button size="small" :loading="healthLoading" @click="loadHealth">
                重新检查
              </el-button>
            </div>
          </template>
          <el-alert
            v-if="healthError"
            type="error"
            :closable="false"
            show-icon
            :title="healthError"
          />
          <el-descriptions v-else-if="me" :column="1" size="small" border>
            <el-descriptions-item label="应用">
              {{ (me.name as string) ?? '—' }}（{{ (me.app_code as string) ?? '—' }}）
            </el-descriptions-item>
            <el-descriptions-item label="key 前缀">
              {{ (me.key_prefix as string) ?? '—' }}
            </el-descriptions-item>
            <el-descriptions-item label="限流">
              {{ rateText }}
            </el-descriptions-item>
            <el-descriptions-item label="查询限制">
              {{ limitsText }}
            </el-descriptions-item>
            <el-descriptions-item label="远端可查表">
              <el-tag
                v-for="t in (me.tables as string[]) ?? []"
                :key="t"
                size="small"
                style="margin-right: 6px"
              >
                {{ t }}
              </el-tag>
            </el-descriptions-item>
          </el-descriptions>
          <el-empty v-else description="尚未检查" :image-size="60" />
        </el-card>
      </el-col>

      <el-col :span="14">
        <el-card shadow="never">
          <template #header>
            <div class="card-head">
              <span>表结构对比（远端 vs 本地表元数据）</span>
              <div>
                <el-button size="small" :loading="diffLoading" @click="loadDiff">刷新对比</el-button>
                <el-button
                  v-if="auth.hasPerm('data_sources.write')"
                  type="primary"
                  size="small"
                  :disabled="selected.length === 0"
                  :loading="syncing"
                  @click="doSync"
                >
                  同步选中（{{ selected.length }}）
                </el-button>
              </div>
            </div>
          </template>

          <el-alert
            v-if="diff && diff.local_only.length"
            type="warning"
            :closable="false"
            show-icon
            style="margin-bottom: 8px"
            title="远端已删除：以下表本地仍登记为本源且在用，但远端已不可查（下架或改名）。核对后可下线。"
          >
            <div v-for="t in diff.local_only" :key="t" class="gone-row">
              <span class="gone-name">{{ t }}</span>
              <el-button link type="primary" size="small" @click="$router.push(`/tables/${t}`)">
                查看
              </el-button>
              <el-button
                v-if="auth.hasPerm('tables.write')"
                link
                type="danger"
                size="small"
                @click="onDisableGone(t)"
              >
                下线
              </el-button>
            </div>
          </el-alert>

          <el-table
            v-loading="diffLoading"
            :data="diff?.tables ?? []"
            size="small"
            @selection-change="(rows: DiffTableEntry[]) => (selected = rows)"
          >
            <el-table-column type="selection" width="40" :selectable="selectable" />
            <el-table-column prop="name" label="表名" min-width="170" />
            <el-table-column label="状态" width="90">
              <template #default="{ row }">
                <StatusTag :status="row.status" kind="data_source_table" />
              </template>
            </el-table-column>
            <el-table-column label="列差异" min-width="220">
              <template #default="{ row }">
                <span v-if="row.status === 'drifted'">
                  <span v-if="row.columns_added.length" class="col-added">
                    +{{ row.columns_added.join(' +') }}
                  </span>
                  <span v-if="row.columns_removed.length" class="col-removed">
                    -{{ row.columns_removed.join(' -') }}
                  </span>
                </span>
                <span v-else-if="row.status === 'conflict'" class="col-removed">
                  与{{ row.conflict_with === 'local' ? '本地表' : `数据源 ${row.conflict_with}` }}同名，不可接入
                </span>
                <span v-else class="muted">—</span>
              </template>
            </el-table-column>
            <el-table-column prop="row_count" label="远端行数" width="110">
              <template #default="{ row }">{{ formatNum(row.row_count) }}</template>
            </el-table-column>
          </el-table>

          <el-alert
            v-if="syncSummary"
            type="success"
            :closable="true"
            show-icon
            style="margin-top: 8px"
            :title="syncSummary"
            @close="syncSummary = ''"
          />
          <div class="hint" style="margin-top: 8px">
            同步把远端表结构写进「表元数据」（来源标记为 {{ code }}）；本地已设的敏感度与列脱敏标记不会被覆盖。
            远端新增列（如新的成本类别）后必须重新同步，否则 SQL 模板的列白名单里没有新列。
            同步后还需把表加进角色包的表 ACL，agent 才可见。
          </div>
        </el-card>
      </el-col>
    </el-row>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import StatusTag from '../../components/StatusTag.vue'
import {
  dataSourcesApi,
  type DataSourceDiff,
  type DiffTableEntry,
} from '../../api/dataSources'
import { humanizeAxiosError } from '../../api/errorMessages'
import { useAuthStore } from '../../stores/auth'
import { formatNum } from '../../utils/format'
import { disableTableWithConfirm } from '../../utils/tableLifecycle'

const route = useRoute()
const auth = useAuthStore()
const code = String(route.params.code)

const me = ref<Record<string, unknown> | null>(null)
const healthLoading = ref(false)
const healthError = ref('')

const rateText = computed(() => {
  const r = me.value?.rate_limit as { per_second?: number; per_minute?: number } | undefined
  if (!r) return '—'
  return `${r.per_second ?? '?'} 次/秒 · ${r.per_minute ?? '?'} 次/分`
})
const limitsText = computed(() => {
  const q = me.value?.query_limits as
    | { default_limit?: number; max_rows?: number; timeout_ms?: number }
    | undefined
  if (!q) return '—'
  return `默认 LIMIT ${q.default_limit ?? '?'} · 上限 ${q.max_rows ?? '?'} 行 · 超时 ${q.timeout_ms ?? '?'}ms`
})

async function loadHealth() {
  healthLoading.value = true
  healthError.value = ''
  try {
    const resp = await dataSourcesApi.health(code)
    me.value = resp.me
  } catch (e) {
    me.value = null
    healthError.value = humanizeAxiosError(e, '远端不可达')
  } finally {
    healthLoading.value = false
  }
}

const diff = ref<DataSourceDiff | null>(null)
const diffLoading = ref(false)
const selected = ref<DiffTableEntry[]>([])
const syncing = ref(false)
const syncSummary = ref('')

function selectable(row: DiffTableEntry) {
  return row.status !== 'conflict' && row.status !== 'archived'
}

async function onDisableGone(name: string) {
  if (!(await disableTableWithConfirm(name)) || !diff.value) return
  diff.value.local_only = diff.value.local_only.filter((t) => t !== name)
}

async function loadDiff() {
  diffLoading.value = true
  try {
    diff.value = await dataSourcesApi.diffTables(code)
  } catch {
    diff.value = null
  } finally {
    diffLoading.value = false
  }
}

async function doSync() {
  syncing.value = true
  try {
    const resp = await dataSourcesApi.syncTables(
      code,
      selected.value.map((r) => r.name),
    )
    const parts = [`已同步 ${resp.upserted.length} 张表`]
    const drift = resp.upserted.filter(
      (u) => u.columns_added.length || u.columns_removed.length,
    )
    for (const u of drift) {
      const seg: string[] = []
      if (u.columns_added.length) seg.push(`新增列 ${u.columns_added.join('、')}`)
      if (u.columns_removed.length) seg.push(`移除列 ${u.columns_removed.join('、')}`)
      parts.push(`${u.name}：${seg.join('；')}`)
    }
    if (resp.conflicts.length)
      parts.push(`跳过同名冲突 ${resp.conflicts.map((c) => c.name).join('、')}`)
    if (resp.not_ready.length)
      parts.push(`跳过远端未就绪 ${resp.not_ready.join('、')}（底表尚未建成，稍后再同步）`)
    if (resp.skipped_archived?.length)
      parts.push(`跳过已下线 ${resp.skipped_archived.join('、')}（要用先在表元数据归档页恢复）`)
    syncSummary.value = parts.join('。')
    // 同步响应本身就是最新结构，就地把已同步表置为 synced，
    // 不再整页 loadDiff（那是对远端的 1+N 次重复请求，很容易吃满 60 次/分配额）
    const upserted = new Set(resp.upserted.map((u) => u.name))
    const notReady = new Set(resp.not_ready)
    for (const t of diff.value?.tables ?? []) {
      if (upserted.has(t.name)) {
        t.status = 'synced'
        t.columns_added = []
        t.columns_removed = []
      } else if (notReady.has(t.name)) {
        t.status = 'not_ready'
      }
    }
  } finally {
    syncing.value = false
  }
}

onMounted(() => {
  void loadHealth()
  void loadDiff()
})
</script>

<style scoped>
.gone-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 4px;
}
.gone-name {
  font-family: var(--el-font-family-mono, monospace);
}
.col-added {
  color: var(--el-color-success);
  margin-right: 8px;
}
.col-removed {
  color: var(--el-color-danger);
}
.muted {
  color: #c0c4cc;
}
.hint {
  color: #909399;
  font-size: 12px;
  line-height: 1.6;
}
.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
</style>
