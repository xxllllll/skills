# xmem

跨四端统一记忆、ADR 与历史对话毫秒级检索、清洗摘要与会话接力（handoff）引擎：基于纯 Python 3 标准库 + 内置 SQLite FTS5 `trigram` 倒排索引，打通 **Antigravity（Desktop & CLI）、Codex、Pi、Claude** 四大客户端与 iCloud Obsidian `Vault`。

## 四级权威检索体系

1. **Tier 0 (`memo`)**：`~/.config/magpie/shared-memory/{PROFILE.md, MEMO.md, projects/<repo>.md}`（跨端唯一活跃共享记忆真源）
2. **Tier 1 (`adr`)**：`/Volumes/Other/Code/<repo>/{AGENTS.md, README.md, docs/**/*.md, .agents/skills/*/SKILL.md}`（仓库 Git 追踪契约与架构决策）
3. **Tier 2 (`memory`)**：`~/.codex/memories/{memory_summary.md, MEMORY.md}`（Codex 提炼记忆）
4. **Tier 3 (`agy` / `codex` / `pi` / `claude` / `rollout` / `vault`)**：四端历史对话、Codex `rollout_summaries` 与 Obsidian `Vault`

## 常用示例

```sh
xmem index
xmem search "launchd python3" --source memo
xmem search '"SET LOCAL jit=off" CloudSpine' --source memo,adr
xmem read memo:MEMO --toc
xmem read "CloudSpine#Webhook"
xmem read memo:PROFILE
xmem read current --stats
xmem memo list --project homelab
xmem handoff current --dry-run
```

完整参数与架构说明见 `references/usage.md`。
