# 安装 Codex 版 vangogh

已验收环境为 macOS 的 Codex CLI 0.173.0 和 Codex 桌面本地会话。Windows 的手动步骤见文末「Windows 手动安装」一节（尚待真机验收）。安装包从 `<gateway_url>/download/codex-plugin/vangogh-codex-plugin-latest.tar.gz` 下载，同目录的 `<gateway_url>/download/codex-plugin/plugin-version.json` 记录该包的版本与 SHA-256（`sha256` 字段）。token 由运营后台签发后发给使用人。只有线下拿到安装包时，SHA-256 才由发包人一并提供。

**Codex 读到本文档、被要求代为安装时，只按下面「由 Codex 代装」一节执行，不要改走手动安装。**

## 由 Codex 代装

1. 按本机系统运行一键安装命令（要联网并写入用户目录，向用户申请批准）：
   - Windows：`powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "irm <gateway_url>/download/codex-plugin/install-codex.ps1 | iex"`（必须用 `powershell.exe`，即系统自带的 Windows PowerShell 5.1，不要直接在当前会话的 PowerShell 7 里执行 `irm | iex`：部分 Windows 上 PowerShell 7 会报「Your Windows doesn't fully support CET」后崩溃）
   - macOS / Linux：`sh -c "$(curl -fsSL <gateway_url>/download/codex-plugin/install-codex.sh)"`
2. 看安装输出：出现「已有 token，沿用」就跳过本步。出现「还没有配置 token」时，用用户给的 token（没给就向用户要）运行下面的命令写入；它会先向网关验证，通过才写入。不要在回复里复述 token。
   - Windows：`'<token>' | & "$env:USERPROFILE\.vangogh\codex\marketplace\vangogh\scripts\vangogh.cmd" token-set --stdin`
   - macOS / Linux：`printf '%s' '<token>' | /bin/sh "$HOME/.vangogh/codex/marketplace/vangogh/scripts/vangogh.sh" token-set --stdin`
3. 遇到报错：保留报错原文和退出码，可以做只读排查（查版本、路径、文件），不要修改插件文件、不要改系统设置、不要换别的方式绕过；缺 Python 3.9 或找不到 codex 命令时停下，不要自行安装软件。
4. 最后给用户一份安装报告，每项写成功 / 失败，失败的附报错原文：
   - 环境：系统版本与内部版本号、当前会话的 PowerShell 版本（`$PSVersionTable.PSVersion`，Windows）、Codex 版本、Python 版本与路径
   - 一键安装：结果与关键输出
   - token：沿用 / 已写入 / 失败
   - `codex plugin list` 里有没有 vangogh@vangogh-local
5. 告诉用户接下来要做的：完全退出并重新打开 Codex，按提示审阅并信任 vangogh 的 hook（CLI 用 /hooks，桌面版在设置里），然后新开会话说「运行 vangogh-doctor 自检」，把安装报告和自检结果一起反馈给管理员。

## 自己在终端一键安装

有终端的用户也可以自己运行（首装和更新都用它，token 会提示隐藏输入）：

- macOS / Linux：`sh -c "$(curl -fsSL <gateway_url>/download/codex-plugin/install-codex.sh)"`
- Windows（PowerShell）：`powershell -ExecutionPolicy Bypass -c "irm <gateway_url>/download/codex-plugin/install-codex.ps1 | iex"`

前提：Codex 已安装且 `codex` 在 PATH 上，本机有 Python 3.9 及以上。脚本会下载安装包、按 `plugin-version.json` 核对 SHA-256、解压并安装；还没有 token 时提示隐藏输入。装完重启 Codex，审阅并信任 vangogh 的 hook，再用 vangogh-doctor 自检。已安装的插件也可以用插件命令 `update --apply` 更新。

## 手动安装

1. 下载安装包和 `plugin-version.json`，用 `shasum -a 256 <安装包>` 计算 SHA-256，与 `plugin-version.json` 的 `sha256` 字段比对。预期值从该文件读取，不必向用户索要；两者不一致时停止安装并报告，可重新下载一次再比对。核对通过后将包解压到独立目录。进入解出的 `vangogh` 目录，确认存在 `.codex-plugin/plugin.json` 和 `scripts/vangogh.sh`。
2. 在该目录运行 `/bin/sh scripts/vangogh.sh install "<gateway_url>"`。安装器使用当前 Codex 配置，登记私有的本地 marketplace、安装插件并配置一个 Streamable HTTP MCP。通过本地 helper 从 VANGOGH_HOME 读取 Bearer token。默认 VANGOGH_HOME 为 `~/.vangogh`。本地独立测试前请为 Codex 配置和 VANGOGH_HOME 都指定沙箱目录。
3. 用户在自己的终端运行 `/bin/sh scripts/vangogh.sh token-set`，按隐藏输入提示填写 token。凭据存入 VANGOGH_HOME 下的共享 token 文件。多端共享凭据时，确保同一 VANGOGH_HOME 对应同一个网关。与 Claude Code 共用 VANGOGH_HOME 时，token-set 换 token 后 Claude Code 端需重新运行它的安装器，才能换掉写进其配置里的旧 token。
4. 重启正在使用的 Codex。CLI 用 `codex plugin list` 核对 `vangogh@vangogh-local`。桌面版在插件目录核对安装状态。在 CLI 的 `/hooks` 或桌面版的设置中审阅并信任 vangogh 的启动 hook（两个：一个注入说明，一个在后台同步角色）。
5. 在 Codex 内使用 vangogh-doctor 自检，并用 vangogh-ask 打开一次分析会话。完成一次获授权的只读取数后，即可使用 vangogh-collect 整理候选反馈。

更新时按步骤 1 下载新包并与 `plugin-version.json` 核对 SHA-256，然后用新包重复安装。插件代码更改后请重启 Codex，并按界面提示重新审阅 hooks。凭据轮换走 token-set。若安装器报告缺少 Python，本地安装、角色同步和管理入口需要现有的 Python 3.9 或兼容解释器。已安装并配置 token 时，MCP 认证仍可通过自带 Shell helper 工作。

## Windows 手动安装

前提：Windows 10 及以上，已装 Codex（安装脚本装的 `codex.exe` 或 npm 装的 `codex.cmd` 都可以，需在 PATH 上）和 Python 3.9 及以上；在 PowerShell 里操作。插件命令统一用 `& "<vangogh 目录>\scripts\vangogh.cmd"`，它会使用安装时记录的 Python。

1. 下载安装包和 `plugin-version.json`。用 `(Get-FileHash <安装包> -Algorithm SHA256).Hash.ToLower()` 计算 SHA-256，与 `plugin-version.json` 的 `sha256` 字段比对，不一致时停止安装。核对通过后用 `tar -xzf <安装包> -C <独立目录>` 解压（Windows 10 起自带 tar）。进入解出的 `vangogh` 目录，确认存在 `.codex-plugin\plugin.json` 和 `scripts\vangogh_codex.py`。
2. 在该目录运行 `python scripts\vangogh_codex.py install "<gateway_url>"`。安装时用的这个 Python 会被记录下来，hook、鉴权 helper 和插件命令都用它，所以请用之后不会卸载的那个 Python（不要用临时虚拟环境）。PATH 上没有 `python` 时用它的完整路径，或 `py -3`。
3. 在自己的 PowerShell 窗口运行 `& ".\scripts\vangogh.cmd" token-set`，按隐藏输入提示填写 token。
4. 与 macOS 的步骤 4、5 相同：重启 Codex，审阅并信任启动 hook，再用 vangogh-doctor 自检。

说明：Windows 上 hook 由 Codex 用 PowerShell 执行（hooks.json 的 `commandWindows`），MCP 鉴权由 `scripts\headers.py` 提供。Codex 在找不到 PowerShell、退回 cmd 执行 hook 时，hook 不可用。需要从 stdin 提供内容的操作（反馈草稿、追加偏好、合并偏好），在 Windows 上要先把内容写进 UTF-8 文件，再用 `--input-file <文件>` 传入。Windows 上不检查 token 文件的 Unix 权限位，token 文件靠用户目录本身的访问权限保护。
