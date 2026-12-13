---
name: xmem
description: '跨端记忆、ADR 与历史对话毫秒级检索、摘要提取及会话接力（覆盖 Antigravity、Codex、Pi、Claude）'
---

# xmem：跨四端统一记忆与对话上下文引擎

零依赖脚本 `scripts/xmem`（纯 Python 3 标准库 + 内置 SQLite FTS5 `trigram` 索引，已软链至全局 `~/.local/bin/xmem`）统一打通 **提炼记忆库**（Codex `MEMORY.md`、Pi `hermes-memory`、共享 `MEMO.md`）、**项目文档/ADR**（`/Volumes/Other/Code/*/AGENTS.md` 与 `docs/`）以及 **四端会话索引**（Antigravity 桌面及 CLI、Codex、Pi、Claude，长会话截取首尾），并完整提供 Antigravity 长对话清洗与 `handoff` 换新会话接力。

## 按场景选命令

| 场景 | 命令 | 说明 |
| --- | --- | --- |
| 跨端毫秒检索 | `xmem search "<关键词>" [--source all] [--project 仓名]` | 优先展示记忆和 ADR。索引自动增量同步，20 秒内复用上次索引 |
| 读任意端会话/记忆 | `xmem read [target]` | 支持 `current`、任意端 UUID 前缀、`agy:<id>`、 `codex:<id>` / `pi:<id>` / `claude:<id>` |
| 固化新踩坑/结论 | `xmem memo add [--project 仓名] [--tag pitfall] "<标题>" "<结论>"` | 将探索成功后的确定性结论写入跨端共享记忆并即时入索引 |
| 查看共享备忘 | `xmem memo list [-n 20]` | 列出已固化的跨项目运维/踩坑锚点 |
| 索引统计与重建 | `xmem index [--rebuild]` | 增量同步或重建 `~/.cache/xmem/fts.sqlite` 并输出各端文档计数 |
| 列出 AGY 对话/项目 | `xmem list [-s 词] [--all-projects]` / `xmem projects` | 列出 Antigravity 会话（含压缩次数、步数、体积） |
| 体检 AGY 对话/产物 | `xmem info [target]` / `xmem artifacts [target]` | 查看压缩状态、`thinking` 占比、预估交接 Token 与产物路径 |
| 开新对话接力迁移 | `xmem handoff [target] [--dry-run]` | 通过本机 `ConversationService` 新建会话并注入清洗后的上下文 |

## 执行约定

- **检索历史与过往决策首选 `xmem search`**：涉及本机环境、线上服务器踩坑、既有项目历史决策或回溯问题时，先跑 `xmem search "<关键词>"`（必要时限定 `--source memory,adr` 或 `--project <repo>`），**无需用户手动查找和粘贴跨端会话 UUID**，也不要直接 `grep` 原始 `.jsonl`。
- **探索成功后固化（拒绝二次探索）**：多步自由探索才排清的线上隐患、环境怪癖或跨项目事实，收尾时用 `xmem memo add` 固化（单仓库架构规范优先写入该仓 `AGENTS.md` 或 `docs/adr/`）。
- **Antigravity 原生环境与迁移约束**：
  - 涉及 `list` / `info` / `handoff` 或读取 `current` 对话时，通过原生 `run_command` 调用 `xmem` 以继承 `ANTIGRAVITY_CONVERSATION_ID` 与 `ANTIGRAVITY_CSRF_TOKEN`（离线终端会自动降级扫描本地 `brain/`）。
  - 执行 `handoff` 创建新会话前，先跑 `xmem handoff <target> --dry-run` 预览目标项目与预估 Token，未获明确授权不直接创建。
  - 若 `read` 输出较大，使用 `--no-tools` 或 `-o /tmp/xmem-digest.xml --stats` 分段读取，避免撑爆当前上下文窗口。

## 常用组合

```sh
xmem search "SET LOCAL jit=off"
xmem search "批量重命名" --project CloudSpine
xmem search "回滚" --source memory,adr
xmem read 01a26a34 --no-tools
xmem memo add --project CloudSpine --tag pitfall "PG JIT 慢查询阈值" "复杂分页 CTE 在读事务内显式 SET LOCAL jit=off，不改全局参数"
xmem info current
xmem handoff current --dry-run --title "任务续接"
```
