# xmem

跨四端统一记忆、ADR 与历史对话毫秒级检索、清洗摘要与换新会话迁移（handoff）skill：基于纯 Python 3 标准库 + 内置 SQLite FTS5 `trigram` 倒排索引，一次性打通 **Antigravity、Codex、Pi、Claude** 四大客户端的记忆库、项目规范与历史会话日志。

## 核心能力

- **毫秒级跨四端 FTS5 检索（`xmem search`）**：自动增量索引 Codex `MEMORY.md`、Pi `pi-hermes-memory/{MEMORY,failures,USER}.md`、共享 `MEMO.md`、`/Volumes/Other/Code` 下各仓库 `AGENTS.md`/`docs/**/*.md` 以及 AGY / Codex / Pi / Claude 四端会话，含 Antigravity CLI。长会话索引截取首尾，查询耗时随匹配范围和同步量变化，提炼记忆与 ADR 优先置顶。
- **跨端无缝读取（`xmem read`）**：传入任意端的 UUID 前缀（或 `codex:<id>` / `pi:<id>` / `claude:<id>`），自动识别来源并剥离 `thinking`、UI 记账工具与作废重试分支，输出低 Token 干净上下文。
- **探索结论一键固化（`xmem memo`）**：`xmem memo add` 将排障踩坑与环境事实沉淀至 `~/.config/magpie/shared-memory/MEMO.md` 并即时入索引，四端共享。
- **Antigravity 无损接力（`xmem info / handoff`）**：定位最后 `CHECKPOINT`、从 `transcript_full.jsonl` 回填截断字段、通过 `ConversationService` 一键创建新会话续接长任务。

## 常用示例

```sh
xmem index --stats
xmem search "SET LOCAL jit=off"
xmem search "STRM" --source memory,adr
xmem read current --stats
xmem read 01a26a34 --no-tools
xmem memo add --project nas --tag ops "CloudSpine 生产库容器名" "位于 172.16.1.3 容器 cloudspine-postgres"
xmem handoff current --dry-run
```
