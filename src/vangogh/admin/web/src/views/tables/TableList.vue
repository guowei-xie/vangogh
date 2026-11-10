<template>
  <div class="page-toolbar">
    <span style="color: #909399">{{ archived ? '已下线的表（可恢复）' : '业务库表元数据' }}</span>
    <div>
      <el-button @click="load">刷新</el-button>
      <el-button v-if="!archived" plain @click="$router.push('/tables/archived')">
        归档 {{ archivedCount > 0 ? `(${archivedCount})` : '' }}
      </el-button>
      <el-button v-else plain @click="$router.push('/tables')">返回在用</el-button>
    </div>
  </div>

  <el-table :data="rows" v-loading="loading" border>
    <el-table-column prop="name" label="表名" width="240" />
    <el-table-column label="来源" width="110">
      <template #default="{ row }">
        <TableSourceTag :source-code="row.source_code" />
      </template>
    </el-table-column>
    <el-table-column prop="description" label="描述" min-width="360" show-overflow-tooltip />
    <el-table-column label="生效中引用" min-width="260">
      <template #default="{ row }">
        <ActiveRefTags :refs="row.active_refs" />
      </template>
    </el-table-column>
    <el-table-column label="最后同步" width="170">
      <template #default="{ row }">{{ formatDateTime(row.last_synced_at) }}</template>
    </el-table-column>
    <el-table-column label="操作" width="160" fixed="right">
      <template #default="{ row }">
        <el-button link type="primary" @click="$router.push(`/tables/${row.name}`)">
          {{ archived ? '查看' : '查看/编辑' }}
        </el-button>
        <template v-if="canWrite">
          <el-button v-if="!archived" link type="danger" @click="onDisable(row.name)">下线</el-button>
          <el-button v-else link type="primary" @click="onEnable(row.name)">恢复</el-button>
        </template>
      </template>
    </el-table-column>
  </el-table>
</template>

<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import ActiveRefTags from '../../components/ActiveRefTags.vue'
import TableSourceTag from '../../components/TableSourceTag.vue'
import { tablesApi, type TableListItem } from '../../api/tables'
import { useAuthStore } from '../../stores/auth'
import { formatDateTime } from '../../utils/format'
import { disableTableWithConfirm, enableTable } from '../../utils/tableLifecycle'

/** 归档模式：只列已下线的表，操作为「恢复」。由路由 props 注入。 */
const props = defineProps<{ archived?: boolean }>()

const canWrite = useAuthStore().hasPerm('tables.write')
const rows = ref<TableListItem[]>([])
const loading = ref(false)
const archivedCount = ref(0)

// 顶部「归档 (N)」角标：单独拉、失败静默，不拖累主列表（同 AssetCrudPage）
async function refreshArchivedCount() {
  if (props.archived) return
  try {
    archivedCount.value = (await tablesApi.list({ archived: true })).length
  } catch {
    archivedCount.value = 0
  }
}

async function load() {
  loading.value = true
  void refreshArchivedCount()
  try {
    rows.value = await tablesApi.list({ archived: props.archived })
  } finally {
    loading.value = false
  }
}

async function onDisable(name: string) {
  if (await disableTableWithConfirm(name)) await load()
}

async function onEnable(name: string) {
  if (await enableTable(name)) await load()
}

onMounted(load)
// 在用页 ↔ 归档页复用同一组件实例，切换时重新拉
watch(() => props.archived, load)
</script>
