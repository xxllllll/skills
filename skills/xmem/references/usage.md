# `xmem` 完整参考

## 一、跨四端 FTS5 索引与检索架构

1. **四级权威排序（Tier 0 → Tier 3）**：
   - `memo` (Tier 0)：`~/.config/magpie/shared-memory/{PROFILE.md, MEMO.md, projects/<repo>.md}`
   - `adr` (Tier 1)：`/Volumes/Other/Code/<repo>/{AGENTS.md, CLAUDE.md, GEMINI.md, README.md, docs/**/*.md, .agents/skills/*/SKILL.md}`
   - `memory` (Tier 2)：`~/.codex/memories/{memory_summary.md, MEMORY.md}`
   - Tier 3：`agy`（`~/.gemini/{antigravity,antigravity-cli}/brain/*/transcript.jsonl`）、`codex`、`pi`、`claude`（跳过内部 `subagents/workflows/*/journal.jsonl`）、`rollout`（Codex `rollout_summaries`）、`vault`（iCloud Obsidian `Vault`）。
   - 超 `256 KB` 的 Markdown 文档自动保留 `64 KB` 头部（含 YAML Frontmatter / 一级标题）与 `192 KB` 最新尾部并保护 UTF-8 字节边界；`sync_index` 采用锁外扫描提取 + 短事务写入，编辑 `shared-memory/*.md` 自动穿透 `20s` TTL 缓存实时生效。

2. **多词组合与精确短语检索（`xmem search`）**：
   - 默认按空白切分多个关键词做 `AND` 交集匹配（如 `xmem search "launchd python3"` 匹配同时含两词的文档，`<3` 字符短词自动结合 `LIKE` 过滤）；
   - 需要连续字面匹配时用双引号包裹短语（如 `xmem search '"SET LOCAL jit=off" CloudSpine'`）；
   - 传 `-E / --regex` 启用完整正则表达式；传 `-t <target>`、`--since-checkpoint`、`--include-thinking` 或 `--source agy-deep` 时自动切入 Antigravity 单对话/全量 `transcript_full.jsonl` 深度扫描。
   - `--source` 仅接受合法枚举（`all, memo, adr, memory, vault, rollout, agy, codex, pi, claude, agy-deep`），未知值返回退出码 `2`。

3. **目标解析优先级与渐进披露（`xmem read <target>`）**：
   - 显式 `<source>:<id>` 前缀（如 `memo:PROFILE`、`memo:MEMO`、`memory:MEMORY`、`adr:CloudSpine/AGENTS.md`、`codex:<uuid>`）直接按指定源解析；
   - 无前缀且非 `current`/`1..N`/十六进制 UUID 时，优先精确匹配 Tier 0~2 规范文档名（如 `xmem read CloudSpine` 直达 `memo:projects/CloudSpine`），未命中再回退至 AGY 会话标题或跨端路径前缀匹配；
   - **章节目录与按节点读**（仅限 `memo` / `adr` / `memory` / `vault` / `rollout` 等 Markdown 源，对会话传 `--toc` / `--section` 返回退出码 `2`）：
     - `xmem read <doc> --toc [--json]`：忽略代码围栏内伪标题，列出全部 `## `（无 `## ` 时回退 `### `）章节序号、字符/Token 估算与首行摘要；
     - `xmem read "<doc>#<1..N|keyword>"` 或 `xmem read <doc> --section <selector>`：按 1-based 序号精确返回单节，或按标题子串（大小写不敏感）拼接匹配章节并标注 `matched K/N sections`（越界或 0 命中返回退出码 `1` 并列出可用章节）；
     - 超 `max_chars`（默认 `40,000`）整篇截断时自动提示总章节数与 `--toc` / `#<selector>` 无损点读命令。

4. **共享记忆维护契约、凭据守卫与水位预算（`xmem memo` vs 原地修订）**：
   - `xmem memo add [--project <repo|tag>] [--tag ops|pitfall|decision|env] [--allow-secret] "<title>" "<body>"`：
     - 拒绝含 `/`、`\`、`..` 或前导 `.` 的非法项目名，并对真实仓库名做 APFS 大小写归一化；
     - **凭据拒写守卫**：默认拦截 PEM 私钥、主流 API Token 前缀（`sk-` / `ghp_` / `github_pat_` / `AIza` / `AKIA` / `xox*` / `glpat-` / `cfut_`）、三段式 JWT、URL 内嵌账密 / Bark 真实推送 Key 及敏感键值赋值（退出码 `2`，零文件改动），自动放行全大写下划线常量名、`$` 环境变量、路径与 `<REDACTED>` / `YOUR_` 等占位符；确需原样记录时显式传 `--allow-secret`；
     - **同目录原子落盘与容量水位**：经同目录临时文件 `flush + fsync + os.replace` 原子替换并增量刷新 FTS5；当 `MEMO.md > 40KB` 或 `PROFILE.md` / `projects/*.md > 20KB` 时，在 `memo list`、`memo add`（stderr）与 `--toc` 同屏提示归并同类节或下沉至仓内 ADR；
   - 已建立主题化章节的 `shared-memory/projects/<repo>.md` 或需要废止/更新旧结论时，直接编辑对应 `.md` 合并至单一终态，避免时间流水账堆叠。

---

## 二、Antigravity 会话清洗与接力（`list` / `read` / `info` / `artifacts` / `handoff`）

1. **在线与离线双模**：
   - 在线模式通过 `ANTIGRAVITY_LS_ADDRESS` 与 `ANTIGRAVITY_CSRF_TOKEN` 调用本机 `product.v1.ConversationService`；
   - 离线模式自动回退扫描 `~/.gemini/antigravity/brain/` 与 `~/.gemini/antigravity-cli/brain/`。
2. **单调栈回放与清洗规则**：
   - 按 `step_index` 单调栈剔除重发/回退分支；对 `truncated_fields` 自动从 `transcript_full.jsonl` 校验回填；
   - 自动剥离 `thinking`、UI 记账工具（`update_focus` / `update_steps`）与进行中未收尾的当前轮次；完整渲染单块与多块 `edit_file(Edits=[...])`。
3. **常用摘要与接力参数（`read` / `handoff`）**：
   - `--no-tools`（仅保留用户提问与最终回复）、`--max-tool-chars N`（默认 `2000`，`0` 为不截断）、`--pre-turns N`（附带最后 `CHECKPOINT` 前 N 轮）、`--full`（忽略 `CHECKPOINT` 全量清洗）、`--max-chars N`、`-f xml|md|json`、`--stats`、`-o <file>`、`--copy`；
   - `xmem handoff [target] [--dest-project P] [--title T] [--model pro] [-p "<follow-up>"] [--dry-run] [--show-prompt]`：建新会话前须先 `--dry-run` 预览。
