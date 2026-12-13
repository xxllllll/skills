# host-ssh

面向个人多机开发与 Docker 运维的确定性 SSH Skill：把**通用 CLI 逻辑**留在技能仓库，把**真实主机清单与密钥映射**隔离在本机私有文件 `~/.config/host-ssh/hosts.json`，根治 AI Agent 连接服务器时盲猜别名、遍历 `~/.ssh/` 密钥与误触发 SSH Agent（如 Bitwarden）弹窗的问题。

## 设计特点

- **逻辑与私密数据分离**：仓库内零真实 IP、域名、端口与主机拓扑，安全通过 `magpie` 同步给所有 Agent 客户端。
- **确定性连接参数**：`direct` 模式强制 `-F /dev/null -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes -o PreferredAuthentications=publickey`，彻底屏蔽全局 `~/.ssh/config` 与交互式 Agent；`ssh_config` 模式保留 OrbStack 等必需的 `ProxyCommand`/`ProxyUseFdpass`，同时禁用外部 `IdentityAgent`。
- **贴合真实开发工作流**：
  - `exec` 天然透传 stdin，无缝支持 `python3 - <<'PY'`、`docker exec -i ... psql <<'SQL'`、`cat file | ...`；
  - `image-push` 内置跨架构防呆校验（防 ARM64/AMD64 错推）、远端旧镜像回滚 tag、`gzip -1`/`zstd -T0 -1`/`none` 流式传输与远端 Image ID 核验；
  - `sync` 同时提供 `rsync` 增量同步与 `--tar` 流式打包上传（自动附带 macOS `COPYFILE_DISABLE=1`，兼容未装 `rsync` 的精简主机）；
  - `routeros` 类型主机自动拦截 bash/Docker 命令，防止误发 Linux 语法。

## 快速开始

1. 生成本机私有配置模板（权限自动设为 `0600`）：

```sh
scripts/host-ssh init
```

2. 编辑 `~/.config/host-ssh/hosts.json`，填入你的默认专有密钥、主机列表与备注（字段详见 `references/usage.md`）。

3. 一键并发体检全部主机连通性与远端架构：

```sh
scripts/host-ssh list
scripts/host-ssh test
```

## 常用示例

```sh
# 查看单台主机详情与常用目录
scripts/host-ssh show app

# 在指定远端目录执行命令
scripts/host-ssh exec app --cwd /opt/docker -- 'docker compose ps'

# 通过 heredoc 在远端运行多行 Python / SQL（零引号转义负担）
scripts/host-ssh exec app -- docker exec -i app-pg psql -U app -d app <<'SQL'
SELECT now();
SQL

# 单文件上传与下载
scripts/host-ssh cp ./compose.yaml app:/opt/docker/
scripts/host-ssh cp app:/var/log/app.log ./

# 目录同步（默认 rsync；远端无 rsync 时用 --tar）
scripts/host-ssh sync ./dist/ app:/opt/app/dist/ --delete --dry-run
scripts/host-ssh sync ./ cloud:/srv/app --tar --exclude node_modules --exclude .next --exclude .git

# 本地构建镜像流式推送到远端并核验 Image ID
scripts/host-ssh image-push app myapp:latest --backup-tag myapp:prev
scripts/host-ssh image-push app myapp:latest --compress zstd

# 确定性后台本地端口转发（免手敲裸 ssh -N -L）
scripts/host-ssh tunnel start app 6080:6080
scripts/host-ssh tunnel list
scripts/host-ssh tunnel stop 6080
```

## 目录结构

```text
SKILL.md                      触发条件、场景命令速查与防试错铁律
README.md                     设计说明、快速开始与常用示例
references/usage.md           完整子命令参数、hosts.json Schema 与排错手册
references/hosts.example.json 脱敏主机配置模板
scripts/host-ssh              确定性 SSH/SCP/rsync/Docker 推送 CLI（Python 3 标准库，零依赖）
```
