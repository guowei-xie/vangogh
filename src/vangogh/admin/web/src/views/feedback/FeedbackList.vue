<template>
  <ScopedRolePackAlert noun="反馈" />
  <ListPageHeader
    title="反馈池"
    :total="rows.length"
    :filtered-total="lv.displayRows.value.length"
    v-model:keyword="lv.keyword.value"
    search-placeholder="搜索 batch_id / user_label / 角色包"
    :filters-active="lv.isFiltering.value || onlyMine"
    @refresh="load"
    @clear-filters="clearFilters"
  >
    <template #filters>
      <el-segmented v-model="statusFilter" :options="statusOptions" @change="load" />
      <el-tooltip content="只看我处理过的反馈" placement="top">
        <el-switch
          v-model="onlyMine"
          inline-prompt
          active-text="我的"
          inactive-text="全部"
        />
      </el-tooltip>
    </template>
  </ListPageHeader>

  <el-table
    :data="visibleRows"
    v-loading="loading"
    border
    @sort-change="lv.onSortChange"
  >
    <el-table-column prop="id" label="ID" width="80" sortable="custom" />
    <el-table-column prop="batch_id" label="batch_id" width="200" show-overflow-tooltip />
    <el-table-column prop="user_label" label="user_label" width="160" show-overflow-tooltip />
    <el-table-column label="状态" width="120">
      <template #default="{ row }">
        <StatusTag :status="row.status" kind="feedback" variant="dot" />
      </template>
    </el-table-column>
    <el-table-column prop="candidate_count" label="候选数" width="100" align="center" sortable="custom">
      <template #default="{ row }">
        <el-tooltip
          v-if="row.status !== 'new' && row.accepted_candidate_count != null"
          :disabled="!isPartial(row)"
          :content="`部分采纳：${row.accepted_candidate_count}/${row.candidate_count} 条入素材池`"
          placement="top"
        >
          <span :class="{ 'partial-count': isPartial(row) }">
            {{ row.accepted_candidate_count }}/{{ row.candidate_count }}
          </span>
        </el-tooltip>
        <span v-else>{{ row.candidate_count }}</span>
      </template>
    </el-table-column>
    <el-table-column label="上下文" width="90" align="center">
      <template #default="{ row }">
        <el-tooltip
          :content="row.has_context ? '已包含 session_scenario + expected_outcome' : '旧数据无上下文'"
          placement="top"
        >
          <el-tag :type="row.has_context ? 'success' : 'info'" size="small">
            {{ row.has_context ? '✓' : '—' }}
          </el-tag>
        </el-tooltip>
      </template>
    </el-table-column>
    <el-table-column label="角色包" min-width="180">
      <template #default="{ row }">{{ formatRolePack(row) }}</template>
    </el-table-column>
    <el-table-column prop="created_at" label="创建时间" width="170" sortable="custom">
      <template #default="{ row }">
        {{ formatDateTime(row.created_at) }}
      </template>
    </el-table-column>
    <el-table-column label="操作" width="120" fixed="right">
      <template #default="{ row }">
        <el-button link type="primary" @click="$router.push(`/feedback/${row.id}`)">
          查看
        </el-button>
      </template>
    </el-table-column>
    <template #empty>
      <el-empty :description="emptyHint" :image-size="80">
        <el-button v-if="lv.isFiltering.value || onlyMine" link @click="clearFilters">
          清除筛选
        </el-button>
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
import { computed, onMounted, ref, watch } from 'vue'
import { feedbackApi, isPartialAccepted, type FeedbackListItem } from '../../api/feedback'
import StatusTag from '../../components/StatusTag.vue'
import ListPageHeader from '../../components/ListPageHeader.vue'
import ScopedRolePackAlert from '../../components/ScopedRolePackAlert.vue'
import { formatDateTime, formatRolePack } from '../../utils/format'
import { useClientPagination } from '../../composables/useClientPagination'
import { useListView } from '../../composables/useListView'
import { useAuthStore } from '../../stores/auth'

const auth = useAuthStore()

const rows = ref<FeedbackListItem[]>([])
const loading = ref(false)
const statusFilter = ref('new')
const onlyMine = ref(false)

const statusOptions = [
  { label: '待处理', value: 'new' },
  { label: '已采纳', value: 'accepted' },
  { label: '已忽略', value: 'rejected' },
  { label: '全部', value: '' },
]

const filteredByMine = computed<FeedbackListItem[]>(() => {
  if (!onlyMine.value) return rows.value
  const me = auth.session?.username
  return rows.value.filter((r) => r.user_label === me)
})

const lv = useListView(filteredByMine, {
  searchAccessor: (r) =>
    `${r.batch_id ?? ''} ${r.user_label ?? ''} ${r.role_pack_code ?? ''} ${r.role_pack_name ?? ''}`,
  defaultSort: { by: 'id', order: 'desc' },
  onReset: () => {
    page.value = 1
  },
})

const { page, pageSize, visibleRows } = useClientPagination(lv.displayRows)

watch(onlyMine, () => {
  page.value = 1
})

const emptyHint = computed(() =>
  lv.isFiltering.value || onlyMine.value ? '没有匹配的反馈' : '暂无数据',
)

async function load() {
  loading.value = true
  try {
    rows.value = await feedbackApi.list(statusFilter.value || undefined)
    page.value = 1
  } finally {
    loading.value = false
  }
}

function clearFilters() {
  lv.reset()
  onlyMine.value = false
}

function isPartial(row: FeedbackListItem) {
  return isPartialAccepted(row.status, row.accepted_candidate_count, row.candidate_count)
}

onMounted(load)
</script>

<style scoped>
.partial-count {
  color: var(--el-color-warning);
  cursor: help;
}
.pager {
  display: flex;
  justify-content: flex-end;
  margin-top: var(--ht-space-3);
}
</style>
