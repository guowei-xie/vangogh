<template>
  <el-tabs v-model="view" class="audit-tabs">
    <!-- 明细与概览是同一批行的两种看法。概览这一半是从分析看板搬过来的：
         运营自己做了什么属于审计，不是用量分析。 -->
    <el-tab-pane label="调用明细" name="detail" />
    <el-tab-pane label="运营动作概览" name="ops" />
  </el-tabs>

  <OpsSummaryView v-if="view === 'ops'" />

  <template v-else>
  <el-form inline>
    <el-form-item label="token_hash">
      <el-input v-model="form.token_hash" style="width: 240px" clearable />
    </el-form-item>
    <el-form-item label="角色包 code">
      <el-input
        v-model="form.role_pack_code"
        placeholder="如 ba_growth"
        style="width: 180px"
        clearable
      />
    </el-form-item>
    <el-form-item label="table">
      <el-input v-model="form.table" style="width: 180px" clearable />
    </el-form-item>
    <el-form-item label="时间范围">
      <el-date-picker
        v-model="dateRange"
        type="datetimerange"
        range-separator="至"
        start-placeholder="from"
        end-placeholder="to"
        value-format="YYYY-MM-DDTHH:mm:ss"
      />
    </el-form-item>
    <el-form-item label="limit">
      <el-input-number v-model="form.limit" :min="1" :max="1000" />
    </el-form-item>
    <el-form-item>
      <el-button type="primary" :loading="loading" @click="onQuery">查询</el-button>
    </el-form-item>
  </el-form>

  <el-table :data="rows" v-loading="loading" border style="margin-top: 8px">
    <el-table-column label="时间" width="170">
      <template #default="{ row }">{{ formatDateTime(row.ts) }}</template>
    </el-table-column>
    <el-table-column prop="tool" label="tool" width="140" />
    <el-table-column prop="ok" label="ok" width="70">
      <template #default="{ row }">
        <el-tag :type="row.ok ? 'success' : 'danger'">{{ row.ok }}</el-tag>
      </template>
    </el-table-column>
    <el-table-column prop="err_code" label="err_code" width="160" />
    <el-table-column label="提交者" min-width="180">
      <template #default="{ row }">
        <el-tooltip
          v-if="row.submitter_source === 'client' && row.token_hash"
          :content="`token_hash: ${row.token_hash}`"
          placement="top"
        >
          <span>
            <el-tag size="small" type="info" effect="plain">客户端</el-tag>
            <span style="margin-left: 6px">{{ row.submitter_label }}</span>
            <span style="margin-left: 6px; color: #909399; font-family: monospace">
              {{ row.token_hash_prefix }}…
            </span>
          </span>
        </el-tooltip>
        <span v-else-if="row.submitter_source === 'data_app'">
          <el-tag size="small" type="success" effect="plain">应用</el-tag>
          <span style="margin-left: 6px">{{ row.submitter_label }}</span>
        </span>
        <span v-else-if="row.submitter_source === 'admin'">
          <el-tag size="small" type="warning" effect="plain">运营</el-tag>
          <span style="margin-left: 6px">{{ row.submitter_label }}</span>
        </span>
        <span v-else style="color: #909399">-</span>
      </template>
    </el-table-column>
    <el-table-column label="角色包" min-width="160">
      <template #default="{ row }">
        <span v-if="row.role_pack_code">
          <span style="font-family: monospace">{{ row.role_pack_code }}</span>
          <span v-if="row.role_pack_name" style="margin-left: 4px; color: #909399">
            · {{ row.role_pack_name }}
          </span>
        </span>
        <span v-else-if="row.role_pack_id">#{{ row.role_pack_id }}</span>
        <span v-else style="color: #909399">-</span>
      </template>
    </el-table-column>
    <el-table-column label="tables">
      <template #default="{ row }">
        <el-tag
          v-for="t in row.tables ?? []"
          :key="t"
          size="small"
          style="margin: 2px"
        >
          {{ t }}
        </el-tag>
      </template>
    </el-table-column>
    <el-table-column prop="latency_ms" label="耗时ms" width="100" />
    <el-table-column prop="rows_returned" label="行数" width="100" />
  </el-table>
  </template>
</template>

<script setup lang="ts">
import { reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { auditApi, type AuditLogItem, type AuditQuery } from '../../api/audit'
import { formatDateTime } from '../../utils/format'
import OpsSummaryView from './OpsSummaryView.vue'

// ?view=ops 是旧看板 source=admin 链接的落点，见 router 的 legacyLensPath
const route = useRoute()
const router = useRouter()
const view = ref((route.query.view as string) === 'ops' ? 'ops' : 'detail')
watch(view, (v) => router.replace({ query: v === 'ops' ? { view: 'ops' } : {} }))

const form = reactive<AuditQuery>({
  token_hash: '',
  role_pack_code: '',
  table: '',
  from: undefined,
  to: undefined,
  limit: 200,
})
const dateRange = ref<[string, string] | null>(null)
const rows = ref<AuditLogItem[]>([])
const loading = ref(false)

async function onQuery() {
  loading.value = true
  try {
    const q: AuditQuery = { limit: form.limit }
    if (form.token_hash) q.token_hash = form.token_hash
    if (form.role_pack_code) q.role_pack_code = form.role_pack_code
    if (form.table) q.table = form.table
    if (dateRange.value?.[0]) q.from = dateRange.value[0]
    if (dateRange.value?.[1]) q.to = dateRange.value[1]
    rows.value = await auditApi.query(q)
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
.audit-tabs {
  margin-bottom: 4px;
}
</style>
