#!/usr/bin/env bash
# 兼容占位，什么都不做。
# 0.1.0 在 hooks.json 里登记过 PreToolUse 钩子（写保护，已在 0.2.0 删除）。
# 会话启动时 Claude Code 把钩子配置读进内存；同一会话里插件被自动更新后，旧配置仍会
# 调这个路径——文件不在就每次 Bash / 改文件都报「PreToolUse hook failed」，直到重启。
# 留一个直接成功退出的空脚本即可。hooks.json 不登记它，新版会话不会执行。
exit 0
