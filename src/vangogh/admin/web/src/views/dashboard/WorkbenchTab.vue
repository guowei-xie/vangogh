<template>
  <div class="workbench">
    <div v-for="(row, i) in rows" :key="i" class="kpi-row" :class="{ 'tab-row': i > 0 }">
      <el-card
        v-for="card in row"
        :key="card.label"
        shadow="never"
        :class="['kpi-card', { 'kpi-card--link': !!card.go }]"
        @click="card.go?.()"
      >
        <div class="kpi-top">
          <div class="kpi-icon" :class="{ 'kpi-icon--muted': !card.severity }">
            <el-icon><component :is="card.icon" /></el-icon>
          </div>
          <span v-if="card.severity" class="kpi-pill" :class="`kpi-pill--${card.severity}`">
            {{ SEVERITY_TEXT[card.severity] }}
          </span>
          <span v-else-if="card.sub" class="kpi-pill kpi-pill--plain">{{ card.sub }}</span>
        </div>
        <div class="kpi-value">{{ card.value }}</div>
        <div class="kpi-label">
          {{ card.label }}
          <el-tooltip v-if="card.hint" :content="card.hint" placement="top">
            <el-icon class="hint-icon"><InfoFilled /></el-icon>
          </el-tooltip>
          <span v-if="card.severity && card.sub" class="kpi-sub">· {{ card.sub }}</span>
        </div>
      </el-card>
    </div>

    <el-row :gutter="16" class="tab-row">
      <el-col :span="12">
        <el-card shadow="never">
          <template #header>
            <div class="panel-header">
              <span class="panel-title">我最近处理过的提案</span>
              <el-tag size="small" type="info" round>{{ myProposals.length }}</el-tag>
              <div class="spacer" />
              <span class="text-muted">
                最近 14 天，处理人 = {{ auth.session?.display_name || auth.session?.username || '—' }}
              </span>
            </div>
          </template>
          <el-table :data="myProposals" size="small" :show-header="false" :empty-text="'近 14 天暂无你的处理记录'">
            <el-table-column>
              <template #default="{ row }">
                <div class="row-line">
                  <router-link :to="`/change-proposals/${row.id}`" class="link">
                    #{{ row.id }}
                  </router-link>
                  <el-tag size="small" type="info" effect="plain">
                    {{ categoryLabel(row.target_kind) }}
                  </el-tag>
                  <code class="code-inline">{{ row.target_code }}</code>
                  <StatusTag :status="row.status" kind="change_proposal" variant="dot" />
                  <span class="text-muted">{{ formatDateTime(row.merged_at ?? row.created_at) }}</span>
                </div>
              </template>
            </el-table-column>
          </el-table>
        </el-card>
      </el-col>
      <el-col :span="12">
        <el-card shadow="never">
          <template #header>
            <div class="panel-header">
              <span class="panel-title">超时未处理</span>
              <el-tag size="small" type="warning" round>{{ overdue.length }}</el-tag>
              <div class="spacer" />
              <span class="text-muted">创建 > 3 天仍待复核</span>
            </div>
          </template>
          <el-table :data="overdue" size="small" :show-header="false" :empty-text="'当前没有超时项'">
            <el-table-column>
              <template #default="{ row }">
                <div class="row-line">
                  <router-link :to="`/change-proposals/${row.id}`" class="link">
                    #{{ row.id }}
                  </router-link>
                  <el-tag size="small" type="info" effect="plain">
                    {{ categoryLabel(row.target_kind) }}
                  </el-tag>
                  <code class="code-inline">{{ row.target_code }}</code>
                  <el-tag size="small" type="danger" effect="plain">
                    {{ daysSince(row.created_at) }} 天
                  </el-tag>
                  <span class="text-muted">{{ formatDateTime(row.created_at) }}</span>
                </div>
              </template>
            </el-table-column>
          </el-table>
        </el-card>
      </el-col>
    </el-row>
  </div>
</template>

<script setup lang="ts">
import { computed, markRaw, onMounted, ref, watch, type Component } from 'vue'
import { useRouter } from 'vue-router'
import {
  ChatLineRound,
  CircleCheck,
  Collection,
  DataAnalysis,
  Files,
  Grid,
  InfoFilled,
  Key,
  Operation,
} from '@element-plus/icons-vue'
import dayjs from 'dayjs'
import { tokensApi } from '../../api/tokens'
import { tablesApi } from '../../api/tables'
import { type RolePackListItem } from '../../api/rolePacks'
import { feedbackApi } from '../../api/feedback'
import { feedbackMaterialApi } from '../../api/feedbackMaterials'
import { changeProposalApi, type ProposalListItem } from '../../api/changeProposals'
import { analyticsApi } from '../../api/analytics'
import { daysSince, daysUntil, formatDateTime } from '../../utils/format'
import { categoryLabel } from '../../utils/enums'
import { useAuthStore } from '../../stores/auth'
import StatusTag from '../../components/StatusTag.vue'

type Severity = 'normal' | 'warn' | 'danger'

/** 两排卡片同一种东西：有 severity 的是工作卡（右上角显示拥堵程度），没有的是底数卡（右上角显示 sub）。 */
interface Card {
  label: string
  value: number | string
  sub: string
  hint?: string
  severity?: Severity
  /** 点击去哪；不给就是不可点 */
  go?: () => void
  icon: Component
}

// 角色包列表由父组件统一取一次（/role-packs 会连带跑一次全库过时引用扫描，
// 分析 Tab 的角色筛选下拉也要它，不值得在这里再打一遍）。null = 没取到。
const props = defineProps<{ reloadKey: number; packs: RolePackListItem[] | null }>()
const emit = defineEmits<{ (e: 'go-lens', path: string): void }>()

const auth = useAuthStore()
const router = useRouter()

const SEVERITY_TEXT: Record<Severity, string> = {
  normal: '正常',
  warn: '需关注',
  danger: '超阈值',
}

/**
 * 每张卡的数据来源：权限码只在这里写一次（此前 guarded / subOr / PERM_LABEL 各写一遍，
 * 漏改一处会渲染出「需 undefined 权限」）。中文名用于无权限时的降级文案。
 */
const FEEDS = {
  tokens: { perm: 'tokens.read', name: 'Token 管理' },
  packs: { perm: 'role_packs.read', name: '角色包编排' },
  tables: { perm: 'tables.read', name: '表元数据' },
  feedback: { perm: 'feedback.read', name: '反馈池' },
  materials: { perm: 'feedback_materials.read', name: '素材池' },
  proposals: { perm: 'change_proposals.read', name: '提案池' },
} as const
type FeedKey = keyof typeof FEEDS

/**
 * 无权限就不发请求：client.ts 的响应拦截器对任何非 401 错误都会弹 ElMessage，
 * 工作台一次并发七个列表，权限不全的账号会被红条刷屏。失败也收成 null，
 * 让调用方能直接元组解构，不必再数 allSettled 的下标。
 */
function guarded<T>(key: FeedKey, fn: () => Promise<T>): Promise<T | null> {
  return auth.hasPerm(FEEDS[key].perm) ? fn().catch(() => null) : Promise.resolve(null)
}

/** 拉到了用 ok 文案；没拉到再分「加载失败」与「没权限」——两者要让运营区分得开。 */
function subOr(key: FeedKey, loaded: boolean, ok: string): string {
  if (loaded) return ok
  return auth.hasPerm(FEEDS[key].perm) ? '加载失败' : `需${FEEDS[key].name}权限`
}

/** 一次拉取的原始结果；卡片与两个面板都从它派生，父组件补到 packs 时不必重拉。 */
type Loaded = {
  tokens: Awaited<ReturnType<typeof tokensApi.list>> | null
  tables: Awaited<ReturnType<typeof tablesApi.list>> | null
  fbNew: Awaited<ReturnType<typeof feedbackApi.list>> | null
  matAvail: Awaited<ReturnType<typeof feedbackMaterialApi.list>> | null
  propPending: ProposalListItem[] | null
  propMerged: ProposalListItem[] | null
  usage24h: Awaited<ReturnType<typeof analyticsApi.pulse>> | null
}
const data = ref<Loaded | null>(null)

function severityOf(n: number, warn: number, danger: number): Severity {
  if (n >= danger) return 'danger'
  if (n >= warn) return 'warn'
  return 'normal'
}

const goto = (path: string) => () => void router.push(path)

const workCards = computed<Card[]>(() => {
  const d = data.value
  const mergedIn7d = (d?.propMerged ?? []).filter(
    (p) => p.merged_at && dayjs(p.merged_at).isAfter(dayjs().subtract(7, 'day')),
  ).length
  return [
    {
      label: '待审反馈',
      value: d?.fbNew?.length ?? '—',
      sub: subOr('feedback', !!d?.fbNew, '从 data-collector 进来的新反馈'),
      severity: severityOf(d?.fbNew?.length ?? 0, 1, 10),
      icon: markRaw(ChatLineRound),
      go: goto('/feedback?status=new'),
    },
    {
      label: '待加工素材',
      value: d?.matAvail?.length ?? '—',
      sub: subOr('materials', !!d?.matAvail, 'Agent 可拉取生成提案'),
      severity: severityOf(d?.matAvail?.length ?? 0, 1, 20),
      icon: markRaw(Collection),
      go: goto('/feedback-materials?status=available'),
    },
    {
      label: '待复核提案',
      value: d?.propPending?.length ?? '—',
      sub: subOr('proposals', !!d?.propPending, '等待运营审批合入'),
      severity: severityOf(d?.propPending?.length ?? 0, 1, 5),
      icon: markRaw(Operation),
      go: goto('/change-proposals?status=proposed'),
    },
    {
      label: '近 7 日合入',
      value: d?.propMerged ? mergedIn7d : '—',
      sub: subOr('proposals', !!d?.propMerged, '已写回内容资产'),
      severity: 'normal',
      icon: markRaw(CircleCheck),
      go: goto('/change-proposals?status=merged'),
    },
  ]
})

const baseCards = computed<Card[]>(() => {
  const d = data.value
  const expiring7d = d?.tokens
    ? d.tokens.filter((t) => {
        if (t.status !== 'active') return false
        const days = daysUntil(t.expires_at)
        return days !== null && days >= 0 && days <= 7
      }).length
    : null
  const u = d?.usage24h
  return [
    {
      label: '生效中 Token',
      value: d?.tokens?.length ?? '—',
      sub: subOr('tokens', !!d?.tokens, `7 日到期 ${expiring7d ?? '—'}`),
      icon: markRaw(Key),
      go: goto('/tokens'),
    },
    {
      label: '在用角色包',
      value: props.packs?.length ?? '—',
      sub: subOr(
        'packs',
        !!props.packs,
        `运行中 ${props.packs?.filter((p) => p.status === 'active').length ?? 0}`,
      ),
      icon: markRaw(Files),
      go: goto('/role-packs'),
    },
    {
      label: '在册表数',
      value: d?.tables?.length ?? '—',
      sub: subOr('tables', !!d?.tables, 'tables_meta 行数'),
      icon: markRaw(Grid),
      go: goto('/tables'),
    },
    {
      label: '近 24h 调用',
      value: u?.calls ?? '—',
      sub: u ? `失败 ${u.failed_calls} 次` : '加载失败',
      hint:
        '全链路调用之和（分析师 + 对外应用 + 运营动作），固定近 24h，仅供容量参考。' +
        '三类调用的「活跃」含义不同，不可按人或按应用归因——要看归因请进对应的分析视角。',
      icon: markRaw(DataAnalysis),
      go: () => emit('go-lens', '/analytics/client'),
    },
  ]
})

const rows = computed(() => [workCards.value, baseCards.value])

// "我最近处理过的"：reviewer=当前用户 + 时间窗 14 天内
const myProposals = computed<ProposalListItem[]>(() =>
  (data.value?.propMerged ?? [])
    .filter(
      (p) =>
        p.reviewer === auth.session?.username &&
        p.merged_at &&
        dayjs(p.merged_at).isAfter(dayjs().subtract(14, 'day')),
    )
    .sort((a, b) => (b.merged_at ?? '').localeCompare(a.merged_at ?? ''))
    .slice(0, 8),
)

// "超时未处理"：proposed 且 created_at > 3 天
const overdue = computed<ProposalListItem[]>(() =>
  (data.value?.propPending ?? [])
    .filter((p) => dayjs(p.created_at).isBefore(dayjs().subtract(3, 'day')))
    .sort((a, b) => a.created_at.localeCompare(b.created_at))
    .slice(0, 8),
)

async function load() {
  const [tokens, tables, fbNew, matAvail, propPending, propMerged, usage24h] = await Promise.all([
    guarded('tokens', () => tokensApi.list()),
    guarded('tables', () => tablesApi.list()),
    guarded('feedback', () => feedbackApi.list('new')),
    guarded('materials', () => feedbackMaterialApi.list({ status: 'available' })),
    guarded('proposals', () => changeProposalApi.list({ status: 'proposed' })),
    guarded('proposals', () => changeProposalApi.list({ status: 'merged' })),
    // 近 24h 调用走后端聚合：此前拉审计明细再前端数长度，被 limit=1000 截断后
    // 数字会静默失真。整页已挂 analytics.read，能进到这里就一定有权限。
    analyticsApi.pulse(24).catch(() => null),
  ])
  data.value = { tokens, tables, fbNew, matAvail, propPending, propMerged, usage24h }
}

onMounted(load)
// 壳上的「刷新」按钮对工作台同样生效（props.packs 由父组件负责重取，卡片是派生的）
watch(() => props.reloadKey, load)
</script>

<style scoped>
.workbench {
  display: flex;
  flex-direction: column;
}

/* KPI 卡片行：与 components/StatCards.vue 的 .stat-row/.stat-card 保持同一套度量，
   区别只在这里多了图标、严重度胶囊与点击跳转。 */
.kpi-row {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: var(--ht-space-4);
}
.kpi-card {
  transition: transform 0.15s, box-shadow 0.2s;
}
.kpi-card--link {
  cursor: pointer;
}
.kpi-card:hover {
  transform: translateY(-2px);
  box-shadow: var(--ht-shadow-card-hover);
}
.kpi-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: var(--ht-space-3);
}
.kpi-icon {
  width: 38px;
  height: 38px;
  border-radius: var(--ht-radius-lg);
  background: var(--el-color-primary-light-9);
  color: var(--el-color-primary);
  font-size: 18px;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}
.kpi-icon--muted {
  background: var(--ht-status-draft-bg);
  color: var(--ht-text-muted);
}
.kpi-pill {
  font-size: 11px;
  font-weight: 600;
  padding: 3px 8px;
  border-radius: var(--ht-radius-pill);
  white-space: nowrap;
}
.kpi-pill--normal {
  background: var(--ht-status-draft-bg);
  color: var(--ht-status-draft);
}
.kpi-pill--warn {
  background: var(--ht-status-pending-bg);
  color: var(--ht-status-pending);
}
.kpi-pill--danger {
  background: var(--ht-status-rejected-bg);
  color: var(--ht-status-rejected);
}
.kpi-pill--plain {
  background: none;
  color: var(--ht-text-muted);
  font-weight: 400;
  padding-right: 0;
}
.kpi-value {
  font-size: 26px;
  font-weight: 700;
  color: var(--ht-text-strong);
  margin-bottom: 2px;
}
.kpi-label {
  color: var(--ht-text-muted);
  font-size: var(--ht-font-size-xs);
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
}
.kpi-sub {
  color: var(--ht-text-placeholder);
}
.hint-icon {
  font-size: 13px;
  color: var(--ht-text-placeholder);
}

.row-line {
  display: flex;
  align-items: center;
  gap: var(--ht-space-2);
  font-size: var(--ht-font-size-sm);
}
.link {
  color: var(--el-color-primary);
  font-weight: 500;
}
</style>
