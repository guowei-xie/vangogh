<template>
  <ScopedRolePackAlert noun="素材" />
  <ListPageHeader
    title="素材池"
    :total="rows.length"
    :filtered-total="lv.displayRows.value.length"
    v-model:keyword="lv.keyword.value"
    search-placeholder="搜索 batch_id / 来源反馈 ID / 角色包"
    :filters-active="lv.isFiltering.value"
    @refresh="load"
    @clear-filters="lv.reset()"
  >
    <template #filters>
      <el-segmented v-model="statusFilter" :options="statusOptions" @change="load" />
      <el-select
        v-model="kindFilter"
        placeholder="全部类型"
        clearable
        style="width: 160px"
        @change="load"
      >
        <el-option label="指标" value="metric" />
        <el-option label="SQL 模板" value="sql_template" />
        <el-option label="方法论" value="method" />
        <el-option label="表元数据" value="table_doc" />
        <el-option label="系统提示词" value="system_prompt" />
        <el-option label="工作流" value="workflow" />
        <el-option label="角色包版本" value="role_pack_version" />
      </el-select>
    </template>
  </ListPageHeader>

  <el-table
    :data="visibleRows"
    v-loading="loading"
    border
    @sort-change="lv.onSortChange"
  >
    <el-table-column prop="id" label="ID" width="80" sortable="custom" />
    <el-table-column label="来源反馈" width="120">
      <template #default="{ row }">
        <router-link :to="`/feedback/${row.source_feedback_id}`" class="link">
          #{{ row.source_feedback_id }}
        </router-link>
      </template>
    </el-table-column>
    <el-table-column prop="batch_id" label="batch_id" min-width="180" show-overflow-tooltip />
    <el-table-column label="状态" width="110">
      <template #default="{ row }">
        <StatusTag :status="row.status" kind="feedback_material" variant="dot" />
      </template>
    </el-table-column>
    <el-table-column label="类型" min-width="200">
      <template #default="{ row }">
        <el-tag
          v-for="k in row.target_kinds"
          :key="k"
          size="small"
          type="info"
          effect="plain"
          style="margin-right: 4px"
        >
          {{ categoryLabel(k) }}
        </el-tag>
      </template>
    </el-table-column>
    <el-table-column prop="candidate_count" label="候选数" width="110" align="center" sortable="custom">
      <template #default="{ row }">
        {{ row.candidate_count }}
        <el-tooltip
          v-if="row.reviewer_revised_count || row.has_reviewer_note"
          :content="row.reviewer_revised_count ? `其中 ${row.reviewer_revised_count} 条经审批人修正` : '带审批人补充说明'"
          placement="top"
        >
          <el-tag size="small" type="warning" style="margin-left: 4px">
            {{ row.reviewer_revised_count ? `修正${row.reviewer_revised_count}` : '说明' }}
          </el-tag>
        </el-tooltip>
      </template>
    </el-table-column>
    <el-table-column prop="consume_count" label="消费" width="80" align="center" sortable="custom" />
    <el-table-column label="最近提案" width="110">
      <template #default="{ row }">
        <router-link
          v-if="row.last_proposal_id"
          :to="`/change-proposals/${row.last_proposal_id}`"
          class="link"
        >
          #{{ row.last_proposal_id }}
        </router-link>
        <span v-else style="color: var(--ht-text-muted)">—</span>
      </template>
    </el-table-column>
    <el-table-column prop="updated_at" label="更新时间" width="170" sortable="custom">
      <template #default="{ row }">{{ formatDateTime(row.updated_at) }}</template>
    </el-table-column>
    <el-table-column label="操作" width="100" fixed="right">
      <template #default="{ row }">
        <el-button link type="primary" @click="$router.push(`/feedback-materials/${row.id}`)">
          查看
        </el-button>
      </template>
    </el-table-column>
    <template #empty>
      <el-empty description="没有匹配的素材" :image-size="80">
        <el-button v-if="lv.isFiltering.value" link @click="lv.reset()">清除筛选</el-button>
      </el-empty>
    </template>
  </el-table>

  <div class="pager">
    <el-pagination
      v-model:current-page="page"
      v-model:page-size="pageSize"
      :total="lv.displayRows.value.length"
      :page-sizes="[20, 50, 100]"
      layout="total, sizes, prev, pager, next"
      background
    />
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import {
  feedbackMaterialApi,
  type FeedbackMaterialListItem,
  type FeedbackMaterialStatus,
} from '../../api/feedbackMaterials'
import type { ProposalTargetKind } from '../../api/changeProposals'
import StatusTag from '../../components/StatusTag.vue'
import ListPageHeader from '../../components/ListPageHeader.vue'
import ScopedRolePackAlert from '../../components/ScopedRolePackAlert.vue'
import { formatDateTime } from '../../utils/format'
import { categoryLabel } from '../../utils/enums'
import { useClientPagination } from '../../composables/useClientPagination'
import { useListView } from '../../composables/useListView'

const rows = ref<FeedbackMaterialListItem[]>([])
const loading = ref(false)
const statusFilter = ref<FeedbackMaterialStatus | ''>('available')
const kindFilter = ref<ProposalTargetKind | ''>('')

const statusOptions = [
  { label: '待消费', value: 'available' },
  { label: '已消费', value: 'consumed' },
  { label: '已归档', value: 'archived' },
  { label: '全部', value: '' },
]

const lv = useListView(rows, {
  searchAccessor: (r) =>
    `${r.batch_id ?? ''} ${r.source_feedback_id ?? ''} ${r.role_pack_code ?? ''} ${r.role_pack_name ?? ''}`,
  defaultSort: { by: 'updated_at', order: 'desc' },
  onReset: () => {
    page.value = 1
  },
})

const { page, pageSize, visibleRows } = useClientPagination(lv.displayRows)

async function load() {
  loading.value = true
  try {
    rows.value = await feedbackMaterialApi.list({
      status: statusFilter.value || undefined,
      target_kind: kindFilter.value || undefined,
    })
    page.value = 1
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.pager {
  display: flex;
  justify-content: flex-end;
  margin-top: var(--ht-space-3);
}
.link {
  color: var(--el-color-primary);
}
</style>
