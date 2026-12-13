---
name: commit-message
description: '写、改、审 git commit message 与提交信息时使用，涵盖 type(scope) 标题、拆多条、squash、改写历史、agent 自动提交'
---

# Commit Message 规范

写提交信息之前先看 `git diff --stat`，不要凭改动意图猜；改动的范围决定标题，改动的原因决定正文。

## 标题

```
type(scope): 中文说明（推荐 30–50 字符，硬上限 72，句末不加句号）
```

- `type` 只从十一个里选：`feat fix docs test refactor perf chore build ci style revert`
- `scope` 小写英文：取目录名或领域词（`proxy` `player` `cli` `dashboard`）；全仓级改动（如初始导入、根目录配置）可省略 `(scope)`
- 同一个东西不许有两个叫法，以先出现的为准
- 中文写在冒号后；代码标识符、命令、版本号保留原文

互不依赖、可独立成立且能独立回滚的两件变更必须拆成多条提交（标题出现「和 / 并 / and」时复核是否混入了无关改动，而非机械按字禁词），见 `references/rules.md`。

## 正文

空一行，写 **为什么** 和 **影响面**，用 `-` 列表。diff 已经说明了 what。

满足任一条必须写正文：

- 动了行为、接口、配置默认值
- 单条改动超过 100 行
- 删功能或删文件
- 跨模块

纯格式、纯文档、纯版本号可以只写标题。

## Trailer

按需附在正文末尾（遵循目标仓库 `AGENTS.md` 约定）：

- `Refs: <工单或 issue>` —— 正文提及 `[ABC-123]` 或 `#123` 且标题未标 `(#123)` 时补充
- `Verified: <实际跑过的命令>` —— 记录关键验证命令（不空写「已测试」）
- `Co-authored-by: <agent>` —— 仓库要求保留 Agent 协作署名时附带

## 边界

- 记账、`journal`、`archive` 一类不进主分支；必须提交的机器提交用 `chore(auto):`
- 合并默认 squash，PR 标题即最终标题；分支名不当文案
- 禁止 `git commit --no-verify` 绕过校验；被拦是格式问题，改消息而不是绕

## 自查

```sh
scripts/check-log            # 历史违规分布（只报不改）
scripts/commit-msg .git/COMMIT_EDITMSG   # 手动验一条
```

规则全文 `references/rules.md`，真实 bad→good 对照 `references/examples.md`。
