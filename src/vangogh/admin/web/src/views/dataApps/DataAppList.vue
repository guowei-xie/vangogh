<template>
  <div>
    <ListPageHeader
      title="数据应用"
      :total="items.length"
      :filtered-total="filtered.length"
      v-model:keyword="keyword"
      search-placeholder="按 code / 名称搜索"
      @refresh="load"
    >
      <template #actions>
        <el-button
          v-if="auth.hasPerm('data_apps.write')"
          type="primary"
          @click="showCreate = true"
        >
          新建应用
        </el-button>
      </template>
    </ListPageHeader>

    <el-alert
      type="info"
      :closable="false"
      show-icon
      style="margin-bottom: 12px"
      title="数据应用是对外 SQL 取数服务（/api/v1）的调用方身份：外部系统/工具凭 API key 取数，独立配置表 ACL 与模板白名单，与 AI 角色包解耦。"
    />

    <el-table v-loading="loading" :data="filtered" stripe>
      <el-table-column prop="code" label="code" min-width="160">
        <template #default="{ row }">
          <router-link :to="`/data-apps/${row.id}`" class="link">
            {{ row.code }}
          </router-link>
        </template>
      </el-table-column>
      <el-table-column prop="name" label="名称" min-width="180" />
      <el-table-column label="状态" width="100">
        <template #default="{ row }">
          <StatusTag :status="row.status" kind="data_app" />
        </template>
      </el-table-column>
      <el-table-column label="自由 SQL" width="100">
        <template #default="{ row }">
          <el-tag v-if="row.allow_free_sql" type="warning" size="small">开启</el-tag>
          <el-tag v-else type="info" size="small">关闭</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="active_key_count" label="有效 Key" width="90" />
      <el-table-column label="最近调用" min-width="160">
        <template #default="{ row }">
          {{ row.last_called_at ? formatDateTime(row.last_called_at) : '—' }}
        </template>
      </el-table-column>
      <el-table-column label="创建时间" min-width="160">
        <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
      </el-table-column>
    </el-table>

    <el-dialog v-model="showCreate" title="新建数据应用" width="560">
      <el-form :model="createForm" label-width="130px">
        <el-form-item label="code" required>
          <el-input
            v-model="createForm.code"
            placeholder="外部系统标识，如 bi-report（创建后不可改）"
          />
        </el-form-item>
        <el-form-item label="名称" required>
          <el-input v-model="createForm.name" placeholder="如 BI 报表平台" />
        </el-form-item>
        <el-form-item label="描述">
          <el-input v-model="createForm.description" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item label="允许自由 SQL">
          <el-switch v-model="createForm.allow_free_sql" />
          <div class="hint">
            默认关闭：只能调模板取数接口。仅对可信内部工具开启（仍受只读防护与表 ACL 约束）。
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showCreate = false">取消</el-button>
        <el-button type="primary" :loading="creating" @click="submitCreate">
          创建
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import ListPageHeader from '../../components/ListPageHeader.vue'
import StatusTag from '../../components/StatusTag.vue'
import { dataAppsApi, type DataAppListItem } from '../../api/dataApps'
import { useAuthStore } from '../../stores/auth'
import { formatDateTime } from '../../utils/format'

const auth = useAuthStore()
const router = useRouter()
const items = ref<DataAppListItem[]>([])
const loading = ref(false)
const keyword = ref('')

const filtered = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  if (!kw) return items.value
  return items.value.filter(
    (i) => i.code.toLowerCase().includes(kw) || i.name.toLowerCase().includes(kw),
  )
})

async function load() {
  loading.value = true
  try {
    items.value = await dataAppsApi.list()
  } finally {
    loading.value = false
  }
}
onMounted(load)

const showCreate = ref(false)
const creating = ref(false)
const createForm = reactive({
  code: '',
  name: '',
  description: '',
  allow_free_sql: false,
})

async function submitCreate() {
  if (!createForm.code.trim() || !createForm.name.trim()) {
    ElMessage.warning('code 与名称必填')
    return
  }
  creating.value = true
  try {
    const resp = await dataAppsApi.create({
      code: createForm.code.trim(),
      name: createForm.name.trim(),
      description: createForm.description.trim() || null,
      allow_free_sql: createForm.allow_free_sql,
    })
    ElMessage.success(`已创建 ${resp.code}`)
    showCreate.value = false
    void router.push(`/data-apps/${resp.id}`)
  } finally {
    creating.value = false
  }
}
</script>

<style scoped>
.link {
  color: var(--el-color-primary);
  text-decoration: none;
}
.hint {
  color: #909399;
  font-size: 12px;
  line-height: 1.5;
}
</style>
