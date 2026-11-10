import type { Router } from 'vue-router'
import type { useAuthStore } from '../stores/auth'

type Auth = ReturnType<typeof useAuthStore>

/**
 * 登录落点 / 无权限回退的唯一真源。
 *
 * 看板归并后整页需要 analytics.read，只做反馈或提案的账号进不去首页；
 * 而路由守卫遇到缺权限一律回跳 /dashboard 的话就会无限重定向。所以「该落到哪」
 * 必须集中在这里算一次。
 *
 * 这里只表达**优先级**——「一个人同时有多种权限时，哪个页面最可能是他的主场」，
 * 这是路由表和菜单树都表达不了的新信息，所以刻意与侧栏顺序不同（运营三项被提前，
 * 因为内置「运营」角色同时持有 content_assets.read，按侧栏顺序会落到「指标」页）。
 * 每个路径需要什么权限则从路由表 meta.perm 现取，不在这里抄第二份。
 */
/**
 * 根路径 `/` 的 redirect 目标，也是登录后的默认落点。
 *
 * 路由记录的 redirect 在导航守卫**之前**求值，那时 auth.session 可能还没加载，
 * 所以这里只能是个静态路径，不能按权限算。无权访问它的账号会被守卫接住、
 * 顺延到 firstLandingPath()——守卫也据此判断「这次跳转是系统选的落点，不是用户点错」，
 * 从而不弹「缺少访问权限」。这个字符串只在这里出现一次。
 */
export const ROOT_LANDING = '/dashboard'

const LANDING_ORDER: readonly string[] = [
  ROOT_LANDING,
  '/feedback',
  '/change-proposals',
  '/feedback-materials',
  '/tokens',
  '/data-apps',
  '/role-packs',
  '/system-agents',
  '/content/metrics',
  '/tables',
  '/analytics/client',
  '/analytics/flywheel',
  '/audit',
  '/user-preferences',
  '/plugin-builds',
  '/admin-users',
  '/admin-roles',
]

/** 该账号第一个有权访问的页面；一个都没有则落 /no-access（该路由无 perm，是回退链的终点）。 */
export function firstLandingPath(auth: Auth, router: Router): string {
  const hit = LANDING_ORDER.find((path) => {
    const perm = router.resolve(path).meta?.perm as string | undefined
    // 没有 perm 的路由（理论上不会出现在这张表里）视为人人可进
    return !perm || auth.hasPerm(perm)
  })
  return hit ?? '/no-access'
}
