<template>
  <el-page-header
    @back="$router.push(isArchived ? '/tables/archived' : '/tables')"
    :content="`表元数据 — ${name}`"
  >
    <template #extra>
      <template v-if="detail && canWrite">
        <el-button v-if="!isArchived" type="danger" plain @click="onDisable">下线</el-button>
        <el-button v-else type="primary" plain @click="onEnable">恢复</el-button>
      </template>
    </template>
  </el-page-header>

  <div v-loading="loading" class="table-detail">
    <el-alert
      v-if="isArchived"
      type="warning"
      :closable="false"
      show-icon
      title="这张表已下线：后台默认不展示，模型侧看不到也查不了。恢复后才会重新生效。"
      style="margin-bottom: 12px"
    />
    <el-form label-position="top" class="table-detail__meta">
      <el-form-item label="schema">
        <span>{{ detail?.schema }}</span>
      </el-form-item>
      <el-form-item label="来源">
        <TableSourceTag :source-code="detail?.source_code" />
        <span v-if="detail?.source_code" class="table-detail__source-hint">
          远程数据源，列结构以「远程数据源」页同步为准
        </span>
      </el-form-item>
      <el-form-item label="最后同步">
        <span>{{ detail?.last_synced_at ? formatDateTime(detail.last_synced_at) : '—' }}</span>
      </el-form-item>
      <el-form-item label="description">
        <el-input v-model="form.description" type="textarea" :rows="3" />
      </el-form-item>
      <el-form-item label="sensitivity">
        <el-select v-model="form.sensitivity" style="width: 200px" clearable>
          <el-option label="public" value="public" />
          <el-option label="internal" value="internal" />
          <el-option label="sensitive" value="sensitive" />
        </el-select>
      </el-form-item>
    </el-form>

    <el-divider>引用情况</el-divider>
    <AssetReferencesTable
      :references="detail?.references ?? []"
      @navigate="goRolePack"
    />

    <section class="table-detail__columns">
      <div class="table-detail__columns-label">columns</div>
      <ColumnsEditor v-model="form.columns" />
    </section>

    <div class="table-detail__actions">
      <el-button type="primary" :loading="saving" @click="onSave">保存</el-button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import AssetReferencesTable from '../../components/AssetReferencesTable.vue'
import TableSourceTag from '../../components/TableSourceTag.vue'
import ColumnsEditor from '../../components/ColumnsEditor.vue'
import { tablesApi, type ColumnMeta, type TableDetail } from '../../api/tables'
import { disableTableWithConfirm, enableTable } from '../../utils/tableLifecycle'
import { formatDateTime } from '../../utils/format'
import { useAuthStore } from '../../stores/auth'

const route = useRoute()
const router = useRouter()
const name = route.params.name as string
const detail = ref<TableDetail | null>(null)
const loading = ref(false)
const saving = ref(false)
const isArchived = computed(() => detail.value?.enabled === false)
const canWrite = useAuthStore().hasPerm('tables.write')

const form = reactive({
  description: '',
  sensitivity: '' as '' | 'public' | 'internal' | 'sensitive',
  columns: [] as ColumnMeta[],
})

async function load() {
  loading.value = true
  try {
    detail.value = await tablesApi.get(name)
    form.description = detail.value.description ?? ''
    form.sensitivity = (detail.value.sensitivity as typeof form.sensitivity) ?? ''
    form.columns = detail.value.columns ?? []
  } finally {
    loading.value = false
  }
}

function goRolePack(code: string) {
  void router.push(`/role-packs/${code}`)
}

async function onSave() {
  saving.value = true
  try {
    await tablesApi.patch(name, {
      description: form.description || undefined,
      sensitivity: form.sensitivity || undefined,
      columns_json: form.columns,
    })
    ElMessage.success('已保存')
    await load()
  } finally {
    saving.value = false
  }
}

onMounted(load)

async function onDisable() {
  if (await disableTableWithConfirm(name)) await load()
}

async function onEnable() {
  if (await enableTable(name)) await load()
}
</script>

<style scoped>
.table-detail {
  margin-top: var(--ht-space-4);
  display: flex;
  flex-direction: column;
  gap: var(--ht-space-5);
}
.table-detail__meta {
  max-width: 980px;
}
.table-detail__columns {
  display: flex;
  flex-direction: column;
  gap: var(--ht-space-2);
}
.table-detail__columns-label {
  font-size: var(--ht-font-size-sm);
  color: var(--ht-text-muted);
  line-height: 1.4;
}
.table-detail__actions {
  display: flex;
  gap: var(--ht-space-2);
}
.table-detail__source-hint {
  margin-left: 8px;
  color: #909399;
  font-size: 12px;
}
</style>
