---
description: 写入 vangogh token 到 ~/.vangogh/token
argument-hint: <token>
---

将参数 `$ARGUMENTS` 写入 `~/.vangogh/token` 并设置权限 600。如未传参数，提示用户向管理员申请。

```bash
!mkdir -p ~/.vangogh
if [ -z "$ARGUMENTS" ]; then echo "用法：/vangogh token-set <token>。请先向管理员申请。"; exit 0; fi
printf '%s' "$ARGUMENTS" > ~/.vangogh/token
chmod 600 ~/.vangogh/token
echo "token 已写入 ~/.vangogh/token（仅本机可读）。请重启 Codex 或重新加载窗口后生效。"
```
