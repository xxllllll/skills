# conv-digest

Antigravity 对话摘要提取、全文搜索、体检与换新会话迁移（handoff）skill：面向长对话卡顿或需要开启新会话续接工作的场景，附带零依赖 Python 3 标准库 CLI `scripts/conv-digest`。

> 本技能强依赖 Antigravity 的 `product.v1.ConversationService` 与 `~/.gemini/antigravity/brain/` 日志结构，仅需在 Antigravity 客户端启用。

## 设计初衷

Antigravity 长对话运行到后期容易因步骤过多导致界面卡顿，或需要把已有上下文精简后带入新会话；直接翻原始 `transcript.jsonl` 又会混入大量 `thinking`、UI 记账工具调用与重试产生的废弃分支。`conv-digest` 通过一套统一清洗管道解决这个问题：

- **已压缩对话**：定位最后一个 `CHECKPOINT`，从 `transcript_full.jsonl` 按行完整回填被截断的内容，剔除模板套话与过期后台任务，保留 `# User Requests`、`<summary>`、产物路径 + 压缩后的全部增量步骤。
- **未压缩对话**：复用同一套步骤清洗规则，输出整段有效对话。
- **去噪保干货**：移除 `thinking`、token/模型/耗时统计、作废分支（`step_index` 单调回放）、`update_focus`/`update_steps` 等 UI 噪声；默认保留工具调用与清洗后的工具输出（单条超长默认按 2000 字符头尾截断）。
- **无冲突边界**：默认输出 XML 标签（`<conversation>` / `<turn>` / `<tool_call>` 等）并转义正文中的同名闭合标签，避免与正文内的 Markdown 标题和代码块围栏冲突，同时支持 `--format md` 与 `--format json`。
- **离线自动降级**：在 Antigravity 会话内自动连接 `ConversationService` 按项目过滤；在普通终端无环境变量时自动降级只读扫描 `~/.gemini/antigravity/brain/`。

## 用法

在 Antigravity 中直接用自然语言要求“体检当前对话”“搜一下之前关于 X 的对话”“提取摘要”“把当前对话 handoff 到新会话”，或直接调用 `scripts/conv-digest`。

### 1. 列出项目与对话

```sh
# 列出所有项目及各自 ID、对话数和代表标题
scripts/conv-digest projects

# 列出当前项目对话
scripts/conv-digest list

# 指定其他项目（支持完整 UUID、唯一前缀、current、outside）
scripts/conv-digest list --project 88a7f084
scripts/conv-digest list --project outside

# 按关键词筛选 / 包含已归档 / 跨项目列出
scripts/conv-digest list -s "auth"
scripts/conv-digest list --include-archived
scripts/conv-digest list --all-projects
```

### 2. 读取清洗后的对话摘要

`target` 支持 `current`（默认）、`list` 序号（`1..N`）、UUID 或唯一前缀、标题关键词。

```sh
# 读取当前对话摘要并复制到 macOS 剪贴板（stderr 打印体积统计）
scripts/conv-digest read current --copy --stats

# 导出指定对话到文件
scripts/conv-digest read a1b2c3d4 -o /tmp/handoff.xml --stats

# 单条工具输出不截断（完整保留命令输出/文件内容）
scripts/conv-digest read current --max-tool-chars 0

# 纯问答极简模式（去掉工具调用与输出，仅保留 User + 每轮最终回复）
scripts/conv-digest read a1b2c3d4 --no-tools

# 已压缩对话额外附带压缩前最后 1 轮原始问答
scripts/conv-digest read current --pre-turns 1

# 切换输出格式（默认 xml；可选 md / json）
scripts/conv-digest read current --format md --stats | less
```

> 读取运行中的 `current` 对话时默认自动排除正在执行的最后一轮；如需包含请加 `--include-active-turn`。

### 3. 全文搜索

```sh
# 搜索当前项目下所有有效对话
scripts/conv-digest search "token refresh"

# 仅搜索某个指定对话
scripts/conv-digest search "OutOfMemory" -t a1b2c3d4

# 正则搜索，仅搜问答与摘要，不搜工具输出
scripts/conv-digest search -E "TimeoutError|ConnectionReset" --scope qa

# 仅搜最后一个 CHECKPOINT 及之后的新增内容（更快）
scripts/conv-digest search "migration" --since-checkpoint

# 包含已归档对话，或放开搜索 thinking
scripts/conv-digest search "profiler" --include-archived --include-thinking
```

### 4. 对话体检与产物清单

```sh
# 查看体积构成、压缩次数、作废步数、thinking 占比与默认交接预估 Token
scripts/conv-digest info current

# 列出某对话生成的 artifact 与 scratch 脚本路径
scripts/conv-digest artifacts a1b2c3d4
```

### 5. 一键开新对话并注入上下文（`handoff`）

```sh
# 预览将要创建的元数据、完整正文或导出到文件（不实际创建）
scripts/conv-digest handoff current --dry-run
scripts/conv-digest handoff current --dry-run --show-prompt | less
scripts/conv-digest handoff current --dry-run -o /tmp/handoff_preview.txt

# 在当前项目新建对话并注入上下文
scripts/conv-digest handoff current \
  --title "API refactor (cont.)" \
  --model pro \
  --prompt "继续完成剩余接口验证"
```

### 在新对话中手动接手的提示词示例

如果选择自己开一个空白对话再拉取旧上下文，可直接发送：

> 请使用 `conv-digest` 读取对话 `a1b2c3d4` 的摘要和压缩后上下文，消化后继续我们的工作。

## 目录结构

```text
SKILL.md              触发条件、场景命令速查与执行约束
README.md             设计初衷、常用命令示例与目录说明
references/usage.md   工作原理、完整子命令参数表、输出格式与排错参考
scripts/conv-digest   对话清洗、检索、体检与迁移 CLI（Python 3 标准库，零外部依赖）
```
