<template>
  <div>
    <ListPageHeader
      title="远程数据源"
      :total="items.length"
      :filtered-total="displayRows.length"
      v-model:keyword="keyword"
      search-placeholder="按 code / 地址搜索"
      @refresh="load"
    />

    <el-alert
      type="info"
      :closable="false"
      show-icon
      style="margin-bottom: 12px"
      title="数据源在服务器 config.ini 的 [data_source.*] 段配置（含 API key），此处只读展示；这里能做的是健康检查与把远端表结构同步进表元数据。改配置需运维修改 config.ini 并重启网关。"
    />

    <el-table v-loading="loading" :data="displayRows" stripe>
      <el-table-column prop="code" label="code" width="160">
        <template #default="{ row }">
          <router-link :to="`/data-sources/${row.code}`" class="link">
            {{ row.code }}
          </router-link>
        </template>
      </el-table-column>
      <el-table-column prop="base_url" label="地址" min-width="280" show-overflow-tooltip />
      <el-table-column label="Key" width="90">
        <template #default="{ row }">
          <el-tag v-if="row.api_key_configured" type="success" size="small">已配置</el-tag>
          <el-tag v-else type="danger" size="small">缺失</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="synced_tables" label="已同步表" width="90" />
      <el-table-column label="健康检查" min-width="260">
        <template #default="{ row }">
          <el-button
            size="small"
            :loading="checking === row.code"
            @click="check(row.code)"
          >
            检查
          </el-button>
          <span v-if="health[row.code]" class="health-line">
            <el-tag
              :type="health[row.code].ok ? 'success' : 'danger'"
              size="small"
            >
              {{ health[row.code].ok ? '正常' : '异常' }}
            </el-tag>
            {{ health[row.code].text }}
          </span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="100" fixed="right">
        <template #default="{ row }">
          <el-button link type="primary" @click="$router.push(`/data-sources/${row.code}`)">
            详情
          </el-button>
        </template>
      </el-table-column>
    </el-table>
  </div>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import ListPageHeader from '../../components/ListPageHeader.vue'
import { dataSourcesApi, type DataSourceItem } from '../../api/dataSources'
import { humanizeAxiosError } from '../../api/errorMessages'
import { useListView } from '../../composables/useListView'

const items = ref<DataSourceItem[]>([])
const loading = ref(false)
const checking = ref<string | null>(null)
const health = reactive<Record<string, { ok: boolean; text: string }>>({})

const { keyword, displayRows } = useListView(items, {
  searchAccessor: (i) => `${i.code} ${i.base_url}`,
})

async function load() {
  loading.value = true
  try {
    items.value = await dataSourcesApi.list()
  } finally {
    loading.value = false
  }
}
onMounted(load)

async function check(code: string) {
  checking.value = code
  try {
    const resp = await dataSourcesApi.health(code)
    const me = resp.me as { name?: string; app_code?: string; tables?: string[] }
    const tables = Array.isArray(me.tables) ? me.tables.length : '?'
    health[code] = {
      ok: true,
      text: `${me.name ?? me.app_code ?? ''} · 可查 ${tables} 张表`,
    }
  } catch (e) {
    // client 拦截器已弹错误提示，这里只留行内状态
    health[code] = { ok: false, text: humanizeAxiosError(e, '不可达') }
  } finally {
    checking.value = null
  }
}
</script>

<style scoped>
.link {
  color: var(--el-color-primary);
  text-decoration: none;
}
.health-line {
  margin-left: 8px;
  color: #909399;
  font-size: 12px;
}
</style>
