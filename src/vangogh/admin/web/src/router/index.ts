import {
  createRouter,
  createWebHistory,
  type LocationQueryRaw,
  type RouteRecordRaw,
} from 'vue-router'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '../stores/auth'
import { appBasePath } from '../utils/appBase'
import { firstLandingPath, ROOT_LANDING } from './landing'


type Query = LocationQueryRaw

/**
 * 旧分享链接 → 新视角。
 *
 * 「来源」曾经是看板上的一个下拉，四个值共用同一套 Tab；现在它是三个独立页面。
 * 这个映射让 ?source=data_app 这类老链接落到它本来就想去的地方，而不是打开一个
 * 结构上不成立的组合。
 */
function legacyLensPath(q: Query): string {
  if (q.source === 'data_app') return '/analytics/data-apps'
  // 运营动作不是用量分析，它现在归审计中心
  if (q.source === 'admin') return '/audit'
  // 飞轮从「内容」Tab 里拆了出来，只吃时间窗
  if (q.tab === 'content') return '/analytics/flywheel'
  return '/analytics/client'
}

/** 只带走新视角认得的参数：多传一个后端会 400（这是刻意的，见 _analytics_scope）。 */
function legacyQuery(q: Query): LocationQueryRaw {
  const { from, to, granularity, preset, role_code: roleCode } = q
  const path = legacyLensPath(q)
  return {
    ...(from ? { from } : {}),
    ...(to ? { to } : {}),
    ...(granularity ? { granularity } : {}),
    ...(preset ? { preset } : {}),
    // 角色包筛选只有分析师视角认
    ...(roleCode && path === '/analytics/client' ? { role_code: roleCode } : {}),
  }
}

// 面包屑约定：meta.breadcrumb 形如 ['访问治理', '角色包编排', '版本详情']，AdminLayout 顶栏据此渲染
// 权限约定：meta.perm 一个权限码 → 访问该路由需命中（超管 bypass）；缺省 = 任意已登录账号可访问。
const routes: RouteRecordRaw[] = [
  {
    path: '/login',
    name: 'login',
    component: () => import('../views/Login.vue'),
    meta: { public: true },
  },
  {
    path: '/login/callback',
    name: 'login-callback',
    component: () => import('../views/LoginCallback.vue'),
    meta: { public: true },
  },
  {
    path: '/',
    component: () => import('../layouts/AdminLayout.vue'),
    children: [
      { path: '', redirect: ROOT_LANDING },
      {
        path: 'dashboard',
        name: 'dashboard',
        component: () => import('../views/dashboard/DashboardPage.vue'),
        meta: { breadcrumb: ['看板'], menuKey: '/dashboard', perm: 'analytics.read' },
      },
      {
        path: 'analytics/client',
        name: 'analytics-client',
        component: () => import('../views/analytics/ClientLensPage.vue'),
        meta: {
          breadcrumb: ['运营分析', '分析师使用'],
          menuKey: '/analytics/client',
          perm: 'analytics.read',
        },
      },
      {
        path: 'analytics/data-apps',
        name: 'analytics-data-apps',
        component: () => import('../views/analytics/DataAppLensPage.vue'),
        meta: {
          breadcrumb: ['运营分析', '数据应用用量'],
          menuKey: '/analytics/data-apps',
          // 与端点一致：谁管应用谁看应用用量
          perm: 'data_apps.read',
        },
      },
      {
        path: 'analytics/flywheel',
        name: 'analytics-flywheel',
        component: () => import('../views/analytics/FlywheelPage.vue'),
        meta: {
          breadcrumb: ['运营分析', '内容与飞轮'],
          menuKey: '/analytics/flywheel',
          perm: 'analytics.read',
        },
      },
      {
        // 旧链接迁移。分析视图曾经是「看板」里的四个 Tab + 一个来源筛选器，
        // 手册和聊天记录里散着不少 ?tab=xxx&source=yyy 的分享链接。按 source
        // 把它们送到现在对应的视角，而不是让人看到一个 404。
        path: 'analytics',
        redirect: (to) => ({ path: legacyLensPath(to.query), query: legacyQuery(to.query) }),
      },
      {
        // 无 perm —— 这是「缺权限就回跳」链条的终点，否则会无限重定向
        path: 'no-access',
        name: 'no-access',
        component: () => import('../views/NoAccess.vue'),
        meta: { breadcrumb: ['无可访问页面'] },
      },
      {
        path: 'tokens',
        name: 'tokens',
        component: () => import('../views/tokens/TokenList.vue'),
        meta: { breadcrumb: ['访问治理', 'Token 管理'], menuKey: '/tokens', perm: 'tokens.read' },
      },
      {
        path: 'tokens/archived',
        name: 'tokens-archived',
        component: () => import('../views/tokens/TokenList.vue'),
        props: { archived: true },
        meta: { breadcrumb: ['访问治理', 'Token 管理', '归档'], menuKey: '/tokens', perm: 'tokens.read' },
      },
      {
        path: 'tokens/create',
        name: 'token-create',
        component: () => import('../views/tokens/TokenCreate.vue'),
        meta: { breadcrumb: ['访问治理', 'Token 管理', '新建'], menuKey: '/tokens', perm: 'tokens.write' },
      },
      {
        path: 'tokens/:id',
        name: 'token-detail',
        component: () => import('../views/tokens/TokenDetail.vue'),
        meta: { breadcrumb: ['访问治理', 'Token 管理', '详情'], menuKey: '/tokens', perm: 'tokens.read' },
      },
      {
        path: 'role-packs',
        name: 'role-packs',
        component: () => import('../views/rolePacks/RolePackList.vue'),
        meta: { breadcrumb: ['访问治理', '角色包编排'], menuKey: '/role-packs', perm: 'role_packs.read' },
      },
      {
        path: 'role-packs/archived',
        name: 'role-packs-archived',
        component: () => import('../views/rolePacks/RolePackList.vue'),
        props: { archived: true },
        meta: { breadcrumb: ['访问治理', '角色包编排', '归档'], menuKey: '/role-packs', perm: 'role_packs.read' },
      },
      {
        path: 'role-packs/:code',
        name: 'role-pack-detail',
        component: () => import('../views/rolePacks/RolePackDetail.vue'),
        meta: { breadcrumb: ['访问治理', '角色包编排', '详情'], menuKey: '/role-packs', perm: 'role_packs.read' },
      },
      {
        path: 'role-packs/:code/compose',
        name: 'role-pack-compose',
        component: () => import('../views/rolePacks/ComposeVersion.vue'),
        meta: { breadcrumb: ['访问治理', '角色包编排', '撰写新版本'], menuKey: '/role-packs', perm: 'role_packs.write' },
      },
      {
        path: 'data-apps',
        name: 'data-apps',
        component: () => import('../views/dataApps/DataAppList.vue'),
        meta: { breadcrumb: ['访问治理', '数据应用'], menuKey: '/data-apps', perm: 'data_apps.read' },
      },
      {
        path: 'data-apps/:id',
        name: 'data-app-detail',
        component: () => import('../views/dataApps/DataAppDetail.vue'),
        meta: { breadcrumb: ['访问治理', '数据应用', '详情'], menuKey: '/data-apps', perm: 'data_apps.read' },
      },
      {
        path: 'system-agents',
        name: 'system-agents',
        component: () => import('../views/systemAgents/SystemAgentList.vue'),
        meta: { breadcrumb: ['访问治理', '全局 Agent'], menuKey: '/system-agents', perm: 'system_agents.read' },
      },
      {
        path: 'system-agents/archived',
        name: 'system-agents-archived',
        component: () => import('../views/systemAgents/SystemAgentList.vue'),
        props: { archived: true },
        meta: { breadcrumb: ['访问治理', '全局 Agent', '归档'], menuKey: '/system-agents', perm: 'system_agents.read' },
      },
      {
        path: 'asset-graph',
        name: 'asset-graph',
        component: () => import('../views/assetGraph/AssetGraph.vue'),
        meta: { breadcrumb: ['内容资产', '资产全景'], menuKey: '/asset-graph', perm: 'asset_graph.read' },
      },
      {
        path: 'tables',
        name: 'tables',
        component: () => import('../views/tables/TableList.vue'),
        meta: { breadcrumb: ['内容资产', '表元数据'], menuKey: '/tables', perm: 'tables.read' },
      },
      {
        path: 'tables/archived',
        name: 'tables-archived',
        component: () => import('../views/tables/TableList.vue'),
        props: { archived: true },
        meta: { breadcrumb: ['内容资产', '表元数据', '归档'], menuKey: '/tables', perm: 'tables.read' },
      },
      {
        path: 'tables/:name',
        name: 'table-detail',
        component: () => import('../views/tables/TableDetail.vue'),
        meta: { breadcrumb: ['内容资产', '表元数据', '详情'], menuKey: '/tables', perm: 'tables.read' },
      },
      {
        path: 'data-sources',
        name: 'data-sources',
        component: () => import('../views/dataSources/DataSourceList.vue'),
        meta: { breadcrumb: ['内容资产', '远程数据源'], menuKey: '/data-sources', perm: 'data_sources.read' },
      },
      {
        path: 'data-sources/:code',
        name: 'data-source-detail',
        component: () => import('../views/dataSources/DataSourceDetail.vue'),
        meta: { breadcrumb: ['内容资产', '远程数据源', '详情'], menuKey: '/data-sources', perm: 'data_sources.read' },
      },
      {
        path: 'content/metrics',
        component: () => import('../views/content/Metrics.vue'),
        meta: { breadcrumb: ['内容资产', '内容仓库', '指标'], menuKey: '/content/metrics', perm: 'content_assets.read' },
      },
      {
        path: 'content/metrics/archived',
        component: () => import('../views/content/Metrics.vue'),
        props: { archived: true },
        meta: { breadcrumb: ['内容资产', '内容仓库', '指标', '归档'], menuKey: '/content/metrics', perm: 'content_assets.read' },
      },
      {
        path: 'content/sql-templates',
        component: () => import('../views/content/SqlTemplates.vue'),
        meta: { breadcrumb: ['内容资产', '内容仓库', 'SQL 模板'], menuKey: '/content/sql-templates', perm: 'content_assets.read' },
      },
      {
        path: 'content/sql-templates/archived',
        component: () => import('../views/content/SqlTemplates.vue'),
        props: { archived: true },
        meta: { breadcrumb: ['内容资产', '内容仓库', 'SQL 模板', '归档'], menuKey: '/content/sql-templates', perm: 'content_assets.read' },
      },
      {
        path: 'content/methods',
        component: () => import('../views/content/Methods.vue'),
        meta: { breadcrumb: ['内容资产', '内容仓库', '方法论'], menuKey: '/content/methods', perm: 'content_assets.read' },
      },
      {
        path: 'content/methods/archived',
        component: () => import('../views/content/Methods.vue'),
        props: { archived: true },
        meta: { breadcrumb: ['内容资产', '内容仓库', '方法论', '归档'], menuKey: '/content/methods', perm: 'content_assets.read' },
      },
      {
        path: 'content/system-prompts',
        component: () => import('../views/content/SystemPrompts.vue'),
        meta: { breadcrumb: ['内容资产', '内容仓库', '系统提示词'], menuKey: '/content/system-prompts', perm: 'content_assets.read' },
      },
      {
        path: 'content/system-prompts/archived',
        component: () => import('../views/content/SystemPrompts.vue'),
        props: { archived: true },
        meta: { breadcrumb: ['内容资产', '内容仓库', '系统提示词', '归档'], menuKey: '/content/system-prompts', perm: 'content_assets.read' },
      },
      {
        path: 'content/workflows',
        component: () => import('../views/content/Workflows.vue'),
        meta: { breadcrumb: ['内容资产', '内容仓库', '工作流'], menuKey: '/content/workflows', perm: 'content_assets.read' },
      },
      {
        path: 'content/workflows/archived',
        component: () => import('../views/content/Workflows.vue'),
        props: { archived: true },
        meta: { breadcrumb: ['内容资产', '内容仓库', '工作流', '归档'], menuKey: '/content/workflows', perm: 'content_assets.read' },
      },
      {
        path: 'feedback',
        component: () => import('../views/feedback/FeedbackList.vue'),
        meta: { breadcrumb: ['运营', '反馈池'], menuKey: '/feedback', perm: 'feedback.read' },
      },
      {
        path: 'feedback/:id',
        component: () => import('../views/feedback/FeedbackDetail.vue'),
        meta: { breadcrumb: ['运营', '反馈池', '详情'], menuKey: '/feedback', perm: 'feedback.read' },
      },
      {
        path: 'feedback-materials',
        component: () => import('../views/feedbackMaterials/FeedbackMaterialList.vue'),
        meta: { breadcrumb: ['运营', '素材池'], menuKey: '/feedback-materials', perm: 'feedback_materials.read' },
      },
      {
        path: 'feedback-materials/:id',
        component: () => import('../views/feedbackMaterials/FeedbackMaterialDetail.vue'),
        meta: { breadcrumb: ['运营', '素材池', '详情'], menuKey: '/feedback-materials', perm: 'feedback_materials.read' },
      },
      {
        path: 'change-proposals',
        name: 'change-proposals',
        component: () => import('../views/changeProposals/ProposalList.vue'),
        meta: { breadcrumb: ['运营', '提案池'], menuKey: '/change-proposals', perm: 'change_proposals.read' },
      },
      {
        path: 'change-proposals/:id',
        name: 'change-proposal-detail',
        component: () => import('../views/changeProposals/ProposalDetail.vue'),
        meta: { breadcrumb: ['运营', '提案池', '详情'], menuKey: '/change-proposals', perm: 'change_proposals.read' },
      },
      {
        path: 'audit',
        component: () => import('../views/audit/AuditQuery.vue'),
        meta: { breadcrumb: ['运营', '审计中心'], menuKey: '/audit', perm: 'audit.read' },
      },
      {
        path: 'user-preferences',
        name: 'user-preferences',
        component: () => import('../views/userPreferences/UserPreferenceList.vue'),
        meta: {
          breadcrumb: ['运营', '用户偏好'],
          menuKey: '/user-preferences',
          perm: 'user_preferences.read',
        },
      },
      {
        path: 'plugin-builds',
        name: 'plugin-builds',
        component: () => import('../views/pluginBuilds/PluginBuildPanel.vue'),
        meta: { breadcrumb: ['发布', '插件包发放'], menuKey: '/plugin-builds', perm: 'plugin_builds.read' },
      },
      {
        path: 'admin-users',
        name: 'admin-users',
        component: () => import('../views/adminUsers/UserList.vue'),
        meta: { breadcrumb: ['系统', '后台用户'], menuKey: '/admin-users', perm: 'admin_users.read' },
      },
      {
        path: 'admin-users/archived',
        name: 'admin-users-archived',
        component: () => import('../views/adminUsers/UserList.vue'),
        props: { archived: true },
        meta: { breadcrumb: ['系统', '后台用户', '归档'], menuKey: '/admin-users', perm: 'admin_users.read' },
      },
      {
        path: 'admin-users/:id',
        name: 'admin-user-detail',
        component: () => import('../views/adminUsers/UserDetail.vue'),
        meta: { breadcrumb: ['系统', '后台用户', '详情'], menuKey: '/admin-users', perm: 'admin_users.read' },
      },
      {
        path: 'admin-roles',
        name: 'admin-roles',
        component: () => import('../views/adminRoles/RoleList.vue'),
        meta: { breadcrumb: ['系统', '后台角色'], menuKey: '/admin-roles', perm: 'admin_roles.read' },
      },
      {
        path: 'admin-roles/new',
        name: 'admin-role-create',
        component: () => import('../views/adminRoles/RoleCreate.vue'),
        meta: { breadcrumb: ['系统', '后台角色', '新建'], menuKey: '/admin-roles', perm: 'admin_roles.write' },
      },
      {
        path: 'admin-roles/:id',
        name: 'admin-role-detail',
        component: () => import('../views/adminRoles/RoleDetail.vue'),
        meta: { breadcrumb: ['系统', '后台角色', '详情'], menuKey: '/admin-roles', perm: 'admin_roles.read' },
      },
    ],
  },
]

const router = createRouter({
  history: createWebHistory(appBasePath() + '/'),
  routes,
})

router.beforeEach(async (to) => {
  const auth = useAuthStore()
  if (to.meta.public) return
  if (!auth.isAuthed) {
    return { path: '/login', query: { redirect: to.fullPath } }
  }
  // 凭证在内存里但 session 没加载（例如刚刷新页面 / 上次未拉成功） → 兜底拉一次。
  if (!auth.session) {
    try {
      await auth.loadSession()
    } catch {
      auth.clear()
      return { path: '/login', query: { redirect: to.fullPath } }
    }
  }
  const perm = (to.meta as { perm?: string }).perm
  if (perm && !auth.hasPerm(perm)) {
    // 落到 ROOT_LANDING 的是系统选的（根路径 / 登录回跳），不是用户点错，不提示。
    // firstLandingPath 只返回有权路径或无 perm 的 /no-access，不会再触发本分支。
    if (to.path !== ROOT_LANDING) ElMessage.warning(`缺少访问权限: ${perm}`)
    return { path: firstLandingPath(auth, router) }
  }
})

export default router
