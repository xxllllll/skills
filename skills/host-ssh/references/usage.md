# `host-ssh` 完整参考

## 工作原理

1. **配置加载顺序**：
   - 命令行 `--config <path>`
   - 环境变量 `HOST_SSH_CONFIG`
   - 默认路径 `~/.config/host-ssh/hosts.json`（建议权限 `0600`）
2. **主机解析规则**：
   - 优先大小写不敏感匹配 `name`、`aliases` 或 `host`（IP/域名）；
   - 对 `mode: "ssh_config"` 主机（如 `orb`），支持动态前缀透传，例如 `ubuntu@orb`、`root@fedora@orb` 会匹配到 `orb` 条目并保留完整前缀。
3. **两种连接模式**：
   - `direct`（默认）：强制附加 `-F /dev/null -o BatchMode=yes -o IdentityAgent=none -o IdentitiesOnly=yes -o PreferredAuthentications=publickey -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o LogLevel=ERROR`，显式传 `-i <key>` 与 `-p/-P <port>`，绝不受本机 `~/.ssh/config` 中 `Host *` 与 Bitwarden Agent 影响。
   - `ssh_config`：保留 `~/.ssh/config` 中该 Host 的 `ProxyCommand` / `ProxyUseFdpass` / `IdentityFile`（适合 OrbStack 等依赖本地代理的入口），但仍强制覆盖 `-o BatchMode=yes -o IdentityAgent=none -o LogLevel=ERROR`。
4. **跳板机实现（`proxy_jump` / `--jump`）**：
   - 不使用裸 `-J`（因为 `-F /dev/null` 下 `-J` 无法继承跳板机独立私钥与 `IdentityAgent=none`），而是将跳板机递归编译为完整确定性 `-o ProxyCommand="ssh ... -W %h:%p <jump_target>"`。
5. **为何默认不启用 `ControlPersist`**：
   - 在非交互 Agent 工具（`subprocess.run`）里启用后台 `ControlPersist` 时，派生的 master 进程容易继承 stdout/stderr 管道句柄导致命令挂起直到 persist 超时。为保证绝对稳定，默认每次直接建连。

---

## `hosts.json` 字段规范

参考脱敏模板 `references/hosts.example.json`：

### 顶层字段

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `version` | int | 固定 `1` |
| `defaults` | object | 全局默认值，可被单台主机覆写 |
| `hosts` | array | 主机条目列表 |

### `defaults` 字段

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `key` | `null` | 默认专有私钥路径（支持 `~` 与环境变量） |
| `user` | `"root"` | 默认登录用户名（仅 `direct` 模式） |
| `port` | `22` | 默认端口（仅 `direct` 模式） |
| `connect_timeout` | `10` | SSH 连接超时秒数 |
| `strict_host_key_checking` | `"accept-new"` | 可选 `accept-new` / `yes` / `no` |
| `known_hosts_file` | `null` | 非空时传入 `UserKnownHostsFile=<path>`（如 `/dev/null`） |

### `hosts[]` 条目字段

| 字段 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `name` | 是 | — | 规范短名（唯一，建议全小写） |
| `aliases` | 否 | `[]` | 别名列表（匹配不区分大小写） |
| `mode` | 否 | `"direct"` | `direct` 或 `ssh_config` |
| `host` | `direct` 必填 | — | IP 或域名 |
| `ssh_target` | 否 | 同 `name` | `ssh_config` 模式下传给 `ssh` 的 Host 名 |
| `port` | 否 | 继承 `defaults.port` | SSH 端口 |
| `user` | 否 | 继承 `defaults.user` | 登录用户（`ssh_config` 默认不覆盖） |
| `key` | 否 | 继承 `defaults.key` | 私钥路径；设 `null` 表示不传 `-i` |
| `proxy_jump` | 否 | `null` | 跳板机名（引用同清单内另一主机 `name`） |
| `kind` | 否 | `"linux"` | `linux` / `routeros` / `orbstack` |
| `arch` | 否 | `null` | 预期 CPU 架构（`amd64` / `arm64`，自动归一化 `x86_64`/`aarch64`） |
| `docker` | 否 | `kind != "routeros"` | 是否支持 Docker 与 `image-push` |
| `dirs` | 否 | `[]` | 常用部署/Compose 目录（供 `show` 快速查阅） |
| `notes` | 否 | `""` | 角色、常驻容器或服务备注 |

---

## 子命令详表

### `init [--force]`
从 `references/hosts.example.json` 复制配置骨架到默认路径并设置 `0600` 权限。已存在时不覆盖，除非传 `--force`。

### `list`（别名 `ls`）`[--json]`
以表格或 JSON 列出所有主机、别名、连接目标、类型、架构、密钥文件名与备注。

### `show <host> [--user U] [--jump H] [--json]`
打印单台主机完整配置、常用目录和解析后的精确 `ssh` 命令预览。

### `cmd <host> [--user U] [--jump H]`
仅输出可复制执行的原生 `ssh` 命令字符串（`shlex.join` 转义）。

### `test [host...] [--timeout 12] [--json]`
并发检测单机或全部主机连通性：
- Linux / OrbStack：探测 `uname -m` 与 `docker` 是否可用，比对实测架构与配置的 `arch`（不一致会标 `MISMATCH`）；
- RouterOS：执行只读 `:put [/system resource get architecture-name]`。

### `exec <host> [选项] [-- <cmd...>]`
| 参数 | 说明 |
| --- | --- |
| `--cwd DIR` | 执行前切入远端目录（仅 Linux/OrbStack） |
| `-s, --stdin` | 未提供命令参数时默认用 `bash -s` 执行标准输入脚本 |
| `--timeout N` | 整体执行超时秒数（超时返回 124） |
| `--connect-timeout N` | 覆盖单次连接超时秒数 |
| `--user U` / `--jump H` | 临时覆盖用户或跳板机 |
| `--tty` | 分配伪终端（`-tt`） |

命令拼接规则：
- 传入**单个**参数（如 `-- 'docker ps && df -h'`）：原样交给远端 shell；
- 传入**多个**参数（如 `-- docker ps -a --format 'table {{.Names}}'`）：使用 `shlex.join` 保留带空格参数的引号；
- 只要传入了命令参数，标准输入（管道与 heredoc）即自动透传。

### `cp <src> <dst> [-r] [--legacy] [--timeout N]`
一端为本地路径、一端为 `host:path`。上传本地目录时自动加 `-r`；远端缺少 `sftp-server` 时加 `--legacy`（传 `scp -O`）。

### `sync <src> <dst> [--tar] [--delete] [--exclude PAT]... [--dry-run]`
- **默认 `rsync` 模式**：调用 `rsync -avz -e "<exact ssh>"`，兼容 macOS `openrsync`，支持双向同步与 `--delete`。
- **`--tar` 模式**：本地目录打包流式推送到远端（自动设 `COPYFILE_DISABLE=1` 避免 macOS `._*` 垃圾文件），适合未装 `rsync` 的服务器或源码构建部署；不支持拉取与 `--delete`。
- 默认排除 `.DS_Store`，传 `--no-default-excludes` 关闭。

### `image-push`（别名 `push-image`）`<host> <image> [选项]`
| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--compress` | `gzip` | `gzip`（`gzip -1` / `gunzip`）、`zstd`（`zstd -T0 -1` / `zstd -d`）或 `none` |
| `--backup-tag TAG` | 空 | 推送前在远端为同名旧镜像打回滚 tag（旧镜像不存在则跳过） |
| `--no-check-arch` | 关 | 跳过本地镜像与目标主机 `arch` 一致性检查 |
| `--remote-docker BIN` | `docker` | 自定义远端 docker 命令名 |

流程：本地 `docker image inspect` → 架构校验 →（可选）远端留回滚 tag → `docker save | 压缩 | ssh | 解压 | docker load` → 联合核验远端与本地 Image ID 或 `.RootFS.Layers` + `.Config` 核心字段哈希（兼容 Docker containerd 存储与经典引擎）。

### `tunnel`（别名 `fwd`）`start|list|stop`
- `host-ssh tunnel start <host> <lport>:<rport>`（或 `<lport>:<rhost>:<rport>`，`--bind 127.0.0.1`）：以 `ssh -f -N -o ExitOnForwardFailure=yes -L ...` 建立确定性后台本地端口转发；同本地端口已存在转发隧道时幂等复用。
- `host-ssh tunnel list`：仅列出带 `-N` 的纯后台本地端口转发隧道。
- `host-ssh tunnel stop <lport> | --all`：按精确本地端口（或全部 `-N -L` 后台隧道）关闭转发，绝不误触用户带 `-L` 的交互式远程开发 SSH 会话。

---

## 常见排错

| 现象 | 原因与处理 |
| --- | --- |
| `exit 255` + `Permission denied (publickey)` | 目标主机 `authorized_keys` 未配置清单指定的公钥，或 `user` 不正确；检查 `hosts.json` 对应条目，不要切回 SSH Agent 盲试 |
| `Host key verification failed` | 目标主机重装系统导致指纹变化；确认安全后执行 `ssh-keygen -R <host>` 或对内网重建节点配置 `strict_host_key_checking: "no"` |
| `镜像架构不匹配` | Apple Silicon 本机默认构建 `arm64`，推往 `amd64` 主机需先 `docker buildx build --platform linux/amd64 -t <img:tag> --load .` |
| `rsync: command not found` | 远端未安装 `rsync`，改用 `host-ssh sync --tar ...` |
