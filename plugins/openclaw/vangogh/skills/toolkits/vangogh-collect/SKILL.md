---
name: vangogh-collect
description: |
  显式触发 vangogh data-collector 反馈收集流程（openclaw 端，仅绕过时间节流）。
  Trigger when user mentions: vangogh collect, 整理反馈, 提交反馈给数据分析团队, data-collector。
user-invocable: true
---

# vangogh collect（openclaw 端）

## 用途
显式触发 data-collector 反馈收集流程。openclaw 端没有 Stop hook 自动调起 data-collector 的渠道，所以本 skill / CLI 命令是用户手动整理本轮可沉淀反馈的入口。

## 调用方式
- CLI：`openclaw vangogh-collect [--dry-run]`
- Agent 召唤：让 agent 直接召唤 `vangogh-data-collector` skill 完成实际工作

## 工作流（本 skill 只做调度，重活交给 `vangogh-data-collector`）
1. 把控制权交给 `vangogh-data-collector` skill
2. data-collector 扫描本轮 transcript，按其内部红线产出候选 ChangeProposal
3. 通过 AskUserQuestion / 文本确认让用户逐条勾选
4. 用户勾选后再调远端 MCP `submit_feedback` 上报；`preference` 类落盘到 `~/.vangogh/preferences.md`；`skill_meta` 仅展示

## 红线
- 本 skill 不直接扫 transcript、不调 `submit_feedback`，只做"召唤"
- `--dry-run` 仅传递给 data-collector，使其只展示候选不提交
- 不主动修改本插件目录、`~/.vangogh/preferences.md` 以外的本地文件
