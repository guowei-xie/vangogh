/**
 * 运行时探测应用 base：截取 pathname 中第一个以 /admin 结尾的段。
 * /admin/xxx → '/admin'；/vangogh/admin/xxx → '/vangogh/admin'。
 * 单一构建产物由此同时兼容直连与子路径反代两种入口。
 */
export function appBasePath(): string {
  const m = window.location.pathname.match(/^(.*?\/admin)(?=\/|$)/)
  return m ? m[1] : '/admin'
}
