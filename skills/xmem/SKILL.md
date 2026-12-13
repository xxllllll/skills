---
name: xmem
description: '跨端记忆、ADR 与历史对话毫秒级检索、摘要提取及会话接力（覆盖 Antigravity、Codex、Pi、Claude）'
---

# xmem：跨四端统一记忆与对话上下文引擎

零依赖脚本 `scripts/xmem`（Python 3 标准库 + SQLite FTS5 `trigram` 索引，软链于 `~/.local/bin/xmem`）按四级权威顺序检索与读取：
1. **Tier 0 统一共享真源 (`memo`)**：`~/.config/magpie/shared-memory/{PROFILE.md, MEMO.md, projects/<repo>.md}`
2. **Tier 1 仓库规范与技能 (`adr`)**：`/Volumes/Other/Code/<repo>/{AGENTS.md, README.md, docs/**/*.md, .agents/skills/*/SKILL.md}`
3. **Tier 2 Codex 提炼记忆 (`memory`)**：`~/.codex/memories/{memory_summary.md, MEMORY.md}`
4. **Tier 3 历史冷回溯 (`agy` / `codex` / `pi` / `claude` / `rollout` / `vault`)**：四端对话记录、Codex `rollout_summaries` 与 iCloud Obsidian `Vault`

## 命令速查

| 场景 | 命令 | 说明 |
| --- | --- | --- |
| 跨端毫秒检索 | `xmem search "<关键词>" [--source all\|memo,adr\|vault] [--project 仓名]` | 按 `Tier 0 -> Tier 3` 排序（`--source memory` 自动含 `memo`+`memory`） |
| 精确读取记忆/会话 | `xmem read [target]` | 支持 `current`、仓名（如 `CloudSpine`）、`memo:PROFILE`、`memo:MEMO`、`adr:<path>`、任意端 UUID 前缀 |
| 固化新踩坑/结论 | `xmem memo add [--project 仓名] [--tag pitfall] "<标题>" "<结论>"` | 真实仓库名自动分流至 `shared-memory/projects/<仓名>.md`，通用事实写入 `MEMO.md`（推翻旧结论直接原地编辑对应 `.md`） |
| 查看共享记忆总览 | `xmem memo list [--project 仓名] [-n 20]` | 展示 `shared-memory/` 各档案容量及跨仓近期新增锚点 |
| 索引同步与重建 | `xmem index [--rebuild]` | 增量同步或重建 `~/.cache/xmem/fts.sqlite`（编辑 `shared-memory/` 自动穿透缓存） |
| AGY 会话列表/体检 | `xmem list [-s 词] [--all-projects]` / `xmem info [target]` / `xmem artifacts [target]` | 查看压缩状态、`thinking` 占比、预估交接 Token 与产物路径 |
| 新会话接力迁移 | `xmem handoff [target] [--dry-run]` | 经本机 `ConversationService` 新建会话并注入清洗后的上下文 |

## 操作约束

- 严禁直接 `grep` 原始会话 `.jsonl`；会话读取输出较大时加 `--no-tools` 或 `-o /tmp/xmem-digest.xml --stats` 分段读取，防止撑爆当前上下文。
- 涉及 `list` / `info` / `handoff` 或读取 `current` 对话时，使用原生 `run_command` 调用 `xmem` 以继承 `ANTIGRAVITY_CONVERSATION_ID` 与 `ANTIGRAVITY_CSRF_TOKEN`。
- 执行 `handoff` 建新会话前必须先跑 `xmem handoff <target> --dry-run` 预览目标项目与预估 Token，未获明确授权不直接创建。
