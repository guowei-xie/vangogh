---
description: 用 $EDITOR 打开本地个人偏好文件
allowed-tools: Bash
---

```bash
!mkdir -p ~/.vangogh
F=~/.vangogh/preferences.md
if [ ! -f "$F" ]; then
  PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-${VANGOGH_PLUGIN_DIR:-$HOME/.vangogh/plugin}}"
  DEFAULT_PREFS="$PLUGIN_ROOT/defaults/preferences.md"
  if [ -r "$DEFAULT_PREFS" ]; then
    cp "$DEFAULT_PREFS" "$F"
  else
    cat > "$F" <<'EOF'
# 我的使用偏好

## 默认口径
- 例：「新用户」按"注册当天首单完成"

## 常用维度
- 例：渠道分析默认按 source_id

## 我的提问习惯
- 例：我喜欢先看趋势再看明细

## 不要做的事
- 例：不要主动给结论建议，我自己判断
EOF
  fi
  chmod 600 "$F"
fi
${EDITOR:-vi} "$F"
```
