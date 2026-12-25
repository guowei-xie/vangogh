import type { TokenInstallChannel } from '../../api/tokens'

export type InstallMessageBuilder = (
  channel: TokenInstallChannel,
  token: string,
  userLabel: string,
) => string

/** 各渠道的「装完之后做什么」提示：与对应安装说明文档的自检入口保持一致。 */
const AFTER_INSTALL: Record<string, string> = {
  'claude-code': '装完后请完整退出并重新打开 Claude Code，再在聊天里运行 /vangogh:doctor 自检。',
}

/**
 * Codex：使用人在自己的终端跑一条一键安装命令（下载、核对 SHA-256、安装，最后隐藏输入 token）。
 * token 不交给 AI 代装：token-set 只接受终端隐藏输入。脚本与安装说明同目录发布，
 * 地址由 install_doc_url（…/download/codex-plugin/INSTALL.md）推出。
 */
const buildCodexInstallMessage: InstallMessageBuilder = (channel, token, userLabel) => {
  const doc = channel.install_doc_url ?? ''
  if (!doc) {
    return [
      `${userLabel} 你好，vangogh 的访问 token 已开通（Codex）。`,
      `你的 token：${token}`,
      'Codex 安装包的下载地址暂未配置，请联系管理员获取安装命令。',
      '注意：token 是个人凭证，请勿转发给他人，也不要发进 Codex 对话。',
    ].join('\n')
  }
  const base = doc.replace(/\/[^/]*$/, '')
  return [
    `${userLabel} 你好，vangogh 的访问 token 已开通（Codex）。`,
    '第一步：在你自己的终端运行对应系统的一条命令。它会下载、校验并安装插件，最后提示你粘贴 token（输入时不显示）：',
    `macOS / Linux：sh -c "$(curl -fsSL ${base}/install-codex.sh)"`,
    `Windows（PowerShell）：powershell -ExecutionPolicy Bypass -c "irm ${base}/install-codex.ps1 | iex"`,
    `你的 token：${token}`,
    '第二步：重启 Codex，按提示审阅并信任 vangogh 的 hook，再使用 vangogh-doctor 自检。',
    `前提：已安装 Codex 和 Python 3.9 及以上。完整安装说明：${doc}`,
    '注意：token 是个人凭证，请勿转发给他人，也不要发进 Codex 对话。',
  ].join('\n')
}

/** 拼一段可整段转发给使用人的安装文案（对方再原样发给自己的 AI 客户端执行）。 */
export const buildInstallMessage: InstallMessageBuilder = (channel, token, userLabel) => {
  if (channel.channel === 'codex') return buildCodexInstallMessage(channel, token, userLabel)
  const after = AFTER_INSTALL[channel.channel] ?? '装完后请重启客户端并运行 vangogh doctor 自检。'
  return [
    `${userLabel} 你好，vangogh 的访问 token 已开通。`,
    `请在 ${channel.label} 里新开一个会话，把下面虚线之间的内容整段发给它，它会自动完成安装：`,
    '----------',
    `请按这份文档为我安装 vangogh 插件：${channel.install_doc_url}`,
    `我的 token 是：${token}`,
    '----------',
    after,
    '注意：token 是个人凭证，请勿转发给他人。',
  ].join('\n')
}

/**
 * 后台 PAT → 运营技能安装文案。SKILL_INSTALL.md 要求 agent 收齐令牌与 reviewer_label，
 * 这里一并给出（reviewer_label 取后台账号 username，与 PAT 审计归属一致）。
 */
export const buildPatInstallMessage: InstallMessageBuilder = (channel, token, username) =>
  [
    `${username} 你好，vangogh 运营后台的个人访问令牌已签发。`,
    '请在 Claude Code 里新开一个会话，把下面虚线之间的内容整段发给它，它会自动完成运营技能的安装：',
    '----------',
    `请按这份文档为我安装 vangogh-operate 运营技能：${channel.install_doc_url}`,
    `我的后台个人访问令牌是：${token}`,
    `我的审计署名（reviewer_label）是：${username}`,
    '----------',
    '装完后在 Claude Code 里提到「vangogh 运营后台」相关操作即可触发该技能。',
    '注意：令牌权限等同你的后台账号，请勿转发给他人。',
  ].join('\n')
