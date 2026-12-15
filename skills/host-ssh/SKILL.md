---
name: host-ssh
description: '连接个人服务器、执行 SSH 远程命令、传输文件或推送本地 Docker 镜像时使用，按主机清单与专有密钥一键直连，严禁盲试密钥或触发 Agent 弹窗'
---

# 个人服务器确定性 SSH 工具

通过本技能同级的零依赖脚本 `scripts/host-ssh`（纯 Python 3 标准库）读取本机私有清单 `~/.config/host-ssh/hosts.json`，按主机配置的专用密钥与连接模式一键直连，彻底隔离全局 `~/.ssh/config` 与 SSH Agent（如 Bitwarden）。

执行命令时使用当前 `SKILL.md` 同级的绝对路径 `scripts/host-ssh`。

## 按场景选命令

| 场景 | 命令 | 说明 |
| --- | --- | --- |
| 查主机清单 | `scripts/host-ssh list` | 查看全部主机名、别名、类型、CPU 架构与用途备注 |
| 查单机详情 | `scripts/host-ssh show <host>` | 查看常用目录、服务备注与精确 SSH 命令预览 |
| 连通性体检 | `scripts/host-ssh test [host...]` | 并发测通并核对远端架构与 Docker 可用性 |
| 远端执行命令 | `scripts/host-ssh exec <host> [--cwd dir] -- <cmd>` | 执行单条命令，或经管道/heredoc 无缝透传脚本与 SQL |
| 单文件拷贝 | `scripts/host-ssh cp <src> <dst>` | 用 `host:path` 自动区分上传/下载（目录上传自动 `-r`） |
| 同步目录 | `scripts/host-ssh sync <src> <dst> [--tar]` | 默认 `rsync` 增量同步；远端无 `rsync` 时加 `--tar` 流式打包上传 |
| 推送本地镜像 | `scripts/host-ssh image-push <host> <img:tag>` | 校验架构、可选打回滚 tag、流式 `save\|load` 并核验远端 Image ID / RootFS 层摘要 |
| 后台端口转发 | `scripts/host-ssh tunnel start\|list\|stop ...` | 一键管理本地端口转发（如 `tunnel start nas 6080:6080`），免手敲裸 `ssh -L` |
| 打印原生命令 | `scripts/host-ssh cmd <host>` | 输出带完整确定性参数的原生 `ssh` 命令 |

## 执行约定

- **唯一连接入口**：所有清单内个人服务器的命令、文件传输与镜像推送一律调用 `scripts/host-ssh`，**禁止**手写裸 `ssh`/`scp`/`rsync`。
  - 极少数子命令未覆盖的原生 SSH 高级选项（如 `-L` 端口转发、`-D` 代理），先通过 `scripts/host-ssh cmd <host>` 获取连接前缀后再追加。
  - 目标不在本地 `hosts.json` 清单内时，先提示用户补入清单或由用户明确指定临时连接方式，不自行盲试。
- **先查表再动手**：不确定主机别名、常用目录或架构时先跑 `list` 或 `show <host>`；目标支持大小写不敏感匹配别名/IP 及 `<vm>@orb` 透传。
- **失败即止，严禁试错循环**：认证失败、连接拒绝或超时（如 `exit 255`）时，立刻停止并原样汇报诊断信息，**绝不**扫描 `~/.ssh/` 逐把试密钥、猜测其他用户名或切回 Bitwarden 等 SSH Agent。
- **无缝 stdin 透传**：`exec` 传入远端命令时自动继承标准输入，直接兼容 `python3 - <<'PY'`、`docker exec -i <pg> psql ... <<'SQL'`、`cat file | ...`；若不传命令只喂脚本，使用 `-s/--stdin`（默认 `bash -s`）。
- **镜像推送防错**：本地构建的 Docker 镜像优先走 `image-push`，默认校验本地镜像架构与目标主机 `arch` 一致，并同时支持 Image ID 与 `.RootFS.Layers` 层摘要跨引擎核验（兼容 Docker containerd 存储与经典引擎）；直接覆盖固定标签时建议带 `--backup-tag <prev>`。
- **远端探活与预验闭环（严禁 `sleep` 轮询）**：更新/重启远端容器或拉起后台任务后，优先调用本机 `ops-probe wait --host <host> --container <name> [--url <url>]`（或 `--pid <pid> [--log <path>]`）阻塞等待就绪或进程结束，不手写 `sleep + docker ps / curl` 循环；工作区已登记容器预验契约的项目可直接调用 `repo-gate stage <repo>`（回退调 `--rollback`）。
- **平台与写操作边界**：`kind=routeros` 主机无 bash/Docker，仅传 RouterOS CLI 语法；执行删数据、改防火墙或重启核心反向代理/数据库/DNS 服务前先向用户确认。

## 常用组合

```sh
scripts/host-ssh list
scripts/host-ssh exec app --cwd /opt/docker -- 'docker compose ps'
scripts/host-ssh exec app -- python3 - <<'PY'
import os; print(os.uname())
PY
scripts/host-ssh sync ./dist/ app:/opt/app/dist/ --exclude node_modules --dry-run
scripts/host-ssh sync ./ cloud:/srv/app --tar --exclude node_modules --exclude .git
scripts/host-ssh image-push app myapp:latest --backup-tag myapp:prev --compress gzip
```

完整参数表、私有清单 `hosts.json` 字段规范与排错参考见 `references/usage.md` 与 `references/hosts.example.json`。
