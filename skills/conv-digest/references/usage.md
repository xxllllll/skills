# `conv-digest` 完整参考

## 工作原理

1. **数据源与离线降级**：
   - 在线模式：读取环境变量 `ANTIGRAVITY_LS_ADDRESS`、`ANTIGRAVITY_CSRF_TOKEN`、`ANTIGRAVITY_PROJECT_ID`、`ANTIGRAVITY_CONVERSATION_ID`，通过 HTTP+JSON 调用本机 `product.v1.ConversationService`（`ListConversations`、`GetConversation`、`CreateConversation`）。
   - 离线模式：未检测到服务端环境变量或请求失败时，`list` / `read` / `search` / `info` / `artifacts` 自动降级扫描 `$ANTIGRAVITY_APP_DATA_DIR/brain/`（默认 `~/.gemini/antigravity/brain/`）中含 `transcript.jsonl` 的目录，按修改时间倒序排列。
   - **依赖在线服务的功能**：`projects`、`handoff`（不含离线查看）、以及 `--project <id>` 项目过滤需要本机 `ConversationService` 可用。

2. **日志回放与按需回填**：
   - 优先扫描轻量的 `transcript.jsonl`，通过单调栈按 `step_index` 回放：当新记录的 `step_index <= 栈顶 step_index` 时弹出旧分支，彻底剔除重发/回退产生的作废步骤。
   - 对带有 `truncated_fields` 的关键节点（`CHECKPOINT`、`USER_INPUT`、`PLANNER_RESPONSE` 正文；当 `--max-tool-chars 0` 时也包含工具调用与工具输出），按行号从 `transcript_full.jsonl` 校验 `step_index` 与 `type` 后原地回填。
   - `search` 和 `info` 直接使用 `transcript_full.jsonl`（存在时），确保不遗漏被截断的段落。

3. **噪声过滤规则**：
   - 丢弃 `thinking`、token/耗时/模型统计元数据、`/compact` 指令本身以及默认丢弃的 `SYSTEM_MESSAGE`。
   - 默认忽略 UI 记账工具调用及其返回值：`update_focus`、`update_steps`。
   - 清理工具输出开头重复的 `Created At:` / `Completed At:` 头部与多余空行；长文本采用「前 70% + 省略提示 + 后 30%」头尾截断，保留开头上下文和末尾报错/结论。
   - 解析 `CHECKPOINT` 时自动去除模板引导语、过期 `Running Background Tasks` 与 `Conversation Logs`，保留生成时间、`# User Requests`、`<summary>` 正文与 `[ARTIFACT: ...]` 路径清单。
   - 读取当前运行中对话（`cid == ANTIGRAVITY_CONVERSATION_ID`）时，若服务端状态为 `RUN_STATE_RUNNING` 或最后一轮尚未产生无工具调用的最终回复，默认裁掉该进行中轮次。

4. **Token 估算**：采用混合中英文保守估计（`chars / 2.5`），仅作体积参考。

---

## 全局参数

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--app-data-dir PATH` | `$ANTIGRAVITY_APP_DATA_DIR` 或 `~/.gemini/antigravity` | 覆盖 Antigravity 本地数据目录 |

## 公共项目筛选参数

适用于 `list`、`read`、`search`、`info`、`artifacts`、`handoff`（`--project` 与 `--all-projects` 互斥）：

| 参数 | 说明 |
| --- | --- |
| `--project VALUE` | 指定项目：完整 UUID、唯一前缀、`current`（别名 `self`/`.`）、`outside`（匹配 `outside-of-project`） |
| `--all-projects` | 跨所有项目操作 |

---

## 子命令与参数详表

### 1. `projects`（别名 `proj`）

列出从 `ConversationService` 发现的所有项目。当前项目标 `*` 并置顶，其余按最新更新时间倒序。

| 参数 | 说明 |
| --- | --- |
| `--include-archived` | 包含仅剩已归档对话的项目 |
| `--json` | 输出 JSON |

### 2. `list`（别名 `ls`）

列出当前项目或指定项目的对话，显示 `cp×N+Ms`（已压缩 N 次 + 压缩后 M 步）或 `raw Ns`（未压缩步数）、原始日志大小与更新时间。

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `-s, --search TEXT` | 空 | 按标题、摘要或 ID 子串过滤 |
| `--include-archived` | 关 | 包含已归档对话 |
| `-n, --limit N` | `30` | 最大返回条数 |
| `--json` | 关 | 输出 JSON |

### 3. `read`（别名 `digest`、`dump`）

提取指定对话的清洗后摘要。

**摘要控制参数（同样适用于 `handoff`）：**

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--no-tools` | 关 | 极简纯问答模式：去掉全部工具调用与输出，每轮只留用户输入 + 最终回复 |
| `--max-tool-chars N` | `2000` | 单条工具参数/输出头尾截断字符上限；`0` 表示不截断并从 `transcript_full.jsonl` 回填 |
| `--pre-turns N` | `0` | 已压缩对话额外附带最后一个 `CHECKPOINT` 之前的最后 N 轮有效问答 |
| `--full` | 关 | 忽略 `CHECKPOINT`，清洗输出整段有效对话 |
| `--no-user-requests` | 关 | 省略 `CHECKPOINT` 内的 `# User Requests` 列表 |
| `--include-system` | 关 | 保留 `SYSTEM_MESSAGE`（每条截断 600 字符） |
| `--include-ui-tools` | 关 | 保留 `update_focus` / `update_steps` |
| `--include-active-turn` | 关 | 读取运行中的当前对话时，不裁掉正在执行的最后一轮 |
| `--max-chars N` | `0` | 最终摘要总字符数硬上限（`0` 为不限） |
| `-f, --format FMT` | `xml` | 边界格式：`xml`（默认，防 Markdown 冲突）、`md`（横幅分隔线 + 动态反引号围栏）、`json` |

**`read` 专有输出参数：**

| 参数 | 说明 |
| --- | --- |
| `-o, --output PATH` | 写入文件而非 stdout |
| `--copy` | 通过 `pbcopy` 复制到 macOS 剪贴板 |
| `--stats` | 向 stderr 输出原始体积、输出字符数、估算 Token 与压缩比 |
| `--json` | 输出包含元数据与 `content` 字段的结构化 JSON |

### 4. `search`（别名 `grep`、`find`）

按最新步骤优先（newest-first）搜索，使 `-m` 优先命中最新结论与 `CHECKPOINT`。

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `query` | 必填 | 关键词或正则（配合 `-E`） |
| `-t, --target TARGET` | 空 | 仅搜指定对话；省略则搜索整个项目范围 |
| `--include-archived` | 关 | 包含已归档对话 |
| `-E, --regex` | 关 | 将 `query` 作为正则表达式解析 |
| `-s, --case-sensitive` | 关 | 区分大小写（默认忽略大小写） |
| `--scope SCOPE` | `all` | 搜索范围：`all`、`qa`（用户/回复/CHECKPOINT）、`summary`（标题与 CHECKPOINT）、`tools`（工具调用与输出） |
| `--since-checkpoint` | 关 | 已压缩对话仅从最后一个 `CHECKPOINT` 起向后搜索 |
| `--include-thinking` | 关 | 额外搜索助手 `thinking` 块 |
| `-C, --context N` | `100` | 命中前后展示的上下文字符数 |
| `-m, --max-per-conv N` | `5` | 每个对话最多返回的命中条数（`0` 表示不限） |
| `--no-color` | 关 | 禁用 TTY 下的 ANSI 高亮（非 TTY 自动使用 `«...»` 标记） |
| `--json` | 关 | 输出 JSON |

### 5. `info`（别名 `stat`）

统计日志体积（compact/full）、总行数、作废步数、压缩次数、最后一次压缩时间与干净摘要长度、全量与压缩后步数/`thinking`/工具输出统计，以及默认摘要的估算 Token。支持 `--json`。

### 6. `artifacts`（别名 `art`）

列出 `brain/<cid>/` 顶层文件（自动跳过隐藏文件与 `.metadata.json`）及 `brain/<cid>/scratch/` 下的文件清单与大小、修改时间。支持 `--json`。

### 7. `handoff`（别名 `new`）

基于 `read` 的清洗结果组装中文续接提示词，调用 `ConversationService/CreateConversation` 创建新对话。除复用全部摘要控制参数外，还支持：

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--dest-project VALUE` | 当前项目 | 新对话创建的目标项目 |
| `--title TEXT` | `<原标题> (cont.)` | 新对话标题 |
| `--model NAME` | `pro` | 新对话模型别名或 ID |
| `--tags A,B` | 空 | 逗号分隔标签列表 |
| `-p, --prompt TEXT` | 空 | 追加在摘要后的后续执行指令（留空则提示新会话先消化上下文并等待下一步指令） |
| `--dry-run` | 关 | 仅预览不创建 |
| `--show-prompt` | 关 | 配合 `--dry-run` 将完整 prompt 输出到 stdout |
| `-o, --output PATH` | 空 | 配合 `--dry-run` 将完整 prompt 写入文件 |
| `--json` | 关 | 输出接口返回的 JSON |

---

## 输出格式说明

- **`xml`（默认）**：使用 `<conversation ...>`、`<recent_user_requests>`、`<compaction_summary>`、`<artifacts>`、`<pre_compaction_dialogue>`、`<post_compaction_dialogue>` / `<dialogue>`、`<turn index="N">`、`<user>`、`<assistant>`、`<tool_call>`、`<tool_result>`、`<error>`、`<system>`；自动转义正文里的同名闭合标签，最适合直接喂给模型。
- **`md`**：使用 `========== [...] ==========` 与 `---------- [...] ----------` 横幅分隔，代码块围栏自动按内容最长连续反引号数 +1 动态伸缩，适合人类在终端或编辑器中阅读。
- **`json`**：返回结构化元数据（`id`、`title`、`mode`、`checkpoint_count`、`est_tokens`、`artifacts` 等）以及渲染后的 `content`（默认 XML 文本）。

## 常见排错

- **`ANTIGRAVITY_CONVERSATION_ID is not set`**：在普通终端运行且省略了 `target` 时出现；先运行 `scripts/conv-digest list` 查出序号或 UUID 前缀，再显式传入 `target`。若在 Antigravity 会话内出现此提示或意外进入 `offline-brain`，检查是否误通过常驻 MCP shell 进程执行，改用原生 `run_command` 即可。
- **`ConversationService unavailable`**：`projects`、`handoff` 与 `--project` 需要本机 `ANTIGRAVITY_LS_ADDRESS` 和 `ANTIGRAVITY_CSRF_TOKEN` 环境变量，请在 Antigravity 会话内执行。
- **`pbcopy exited with code ...`**：`--copy` 仅支持 macOS；其他平台请改用 `-o <file>` 或管道转发。
