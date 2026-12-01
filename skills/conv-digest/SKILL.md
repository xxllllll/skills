---
name: conv-digest
description: '提取、搜索、体检与迁移 Antigravity 对话上下文时使用，涵盖长对话换新会话 handoff、精简摘要与跨对话检索'
---

# Antigravity 对话摘要与迁移

仅适用于 **Antigravity** 对话。脚本 `scripts/conv-digest` 基于本机 `ConversationService` 与 `~/.gemini/antigravity/brain/` 日志工作（纯 Python 3 标准库、零依赖）；缺少服务端环境变量时自动降级为只读扫描本地 `brain/` 目录。

执行命令时使用本技能目录下的绝对路径（即当前 `SKILL.md` 同级的 `scripts/conv-digest`）。

## 按场景选命令

| 场景 | 命令 | 说明 |
| --- | --- | --- |
| 列出项目 | `scripts/conv-digest projects` | 查看所有项目 ID、对话数与代表标题（需本机服务在线） |
| 列出对话 | `scripts/conv-digest list [-s 词] [--project <id>]` | 默认列当前项目，显示压缩次数、步数与体积 |
| 体检对话 | `scripts/conv-digest info [target]` | 查看压缩状态、作废步数、`thinking` 占比与预估交接 Token |
| 提取摘要 | `scripts/conv-digest read [target] --stats` | 输出清洗后的低 Token 上下文（默认 XML 边界） |
| 全文搜索 | `scripts/conv-digest search "<query>" [-t target]` | 默认搜当前项目全部有效对话，自动排除作废分支与 `thinking` |
| 查产物清单 | `scripts/conv-digest artifacts [target]` | 列出对话生成的 artifact 与 `scratch/` 脚本路径 |
| 开新对话迁移 | `scripts/conv-digest handoff [target] [选项]` | 通过 `ConversationService` 新建会话并注入清洗后的上下文 |

`target` 默认为 `current`，也支持 `list` 序号（`1..N`）、UUID 或唯一前缀、标题关键词。目标不明确时先跑 `list` 或 `projects`，不要盲猜。

## 执行约定

- **使用原生 shell 执行**：通过 `run_command` 直接调用 `scripts/conv-digest`，避免经由常驻 MCP shell 进程运行，否则拿不到当前会话动态注入的 `ANTIGRAVITY_CONVERSATION_ID` 与 `ANTIGRAVITY_CSRF_TOKEN` 环境变量，会退回离线模式。
- **搜索历史优先用本脚本**：不要直接 `grep` 原始 `transcript.jsonl`。`scripts/conv-digest search` 会读 `transcript_full.jsonl` 避免漏掉截断段，同时通过 `step_index` 回放自动剔除重试/回退产生的作废分支。
- **迁移前先 `--dry-run`**：调用 `handoff` 实际创建新会话前，先跑 `handoff <target> --dry-run` 核对目标项目、标题、模型与预估 Token；除非用户已明确授权直接创建，否则汇报预览结果后再执行。
- **控制上下文体积**：
  - 默认保留工具调用与截断后的工具输出（`--max-tool-chars 2000`），便于新会话直接续接工作；仅需纯问答脉络时加 `--no-tools`。
  - 读取正在运行的 `current` 对话时默认自动裁掉当前未完成的这一轮，避免把“生成摘要”本身混入上下文。
  - 若 `read` 输出过大，用 `-o /tmp/conv-digest.txt --stats` 写到临时文件再分段读取，避免冲掉当前上下文窗口。
- **跨项目操作**：需要操作其他项目时显式传 `--project <id|前缀|outside>` 或 `--all-projects`；`handoff` 跨项目迁移用 `--dest-project <id>`。

## 常用组合

```sh
scripts/conv-digest info current
scripts/conv-digest read <target> --stats
scripts/conv-digest read <target> --no-tools --pre-turns 1
scripts/conv-digest search -E "regex" --scope qa --since-checkpoint
scripts/conv-digest handoff current --dry-run --title "任务续接"
```

完整参数表、输出格式差异与离线排错见 `references/usage.md`。
