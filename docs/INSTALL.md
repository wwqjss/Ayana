# 安装、升级与回滚

适用于 **Ayana v0.10.5**（无 Agent 发行版）。这是项目的安装手册，命令以 Linux 系统安装的默认路径为例。

## 1. 安装条件

| 项目 | 要求 |
| --- | --- |
| 操作系统 | 支持 systemd 的 Linux；用户模式可不使用 systemd |
| 系统权限 | root 可直接安装；普通账号会请求 sudo |
| 软件源 | apt、dnf 或 yum 可用，能提供 Python 3.11+；缺少的系统依赖由引导脚本安装 |
| 系统工具 | Bash 和 curl 用于下载引导脚本；OpenSSH 客户端由脚本准备 |
| 网络 | 能访问受管主机 SSH，以及选择接入的 Prometheus / Alertmanager / 通知服务 |

使用当前系统软件源能提供 Python 3.11+ 的 Debian / Ubuntu 或 dnf / yum 发行版。较旧发行版的软件源若无法满足该版本，脚本会说明缺失条件并停止；先准备受支持的 Python，或使用较新的系统。

自动准备仅用于引导脚本的正常 `--system` 安装。`--check`、`--no-start` 和用户模式不会自动安装系统依赖。直接从源码或解压包运行 `deploy/install.sh` 时，也应先自行准备 Python 3.11+、venv、pip 和 OpenSSH 客户端。

Prometheus、Alertmanager 和机器人渠道均按需接入，不是打开 Web 的前提。

## 2. 安装最新正式版本

```bash
curl -fsSL https://raw.githubusercontent.com/wwqjss/Ayana/main/deploy/bootstrap.sh -o ayana-bootstrap.sh &&
bash ayana-bootstrap.sh --system
```

引导脚本下载发布包并校验 SHA256 后才解压执行。`AYANA_VERSION` 可指定发布标签；
`AYANA_SHA256` 可显式指定期望摘要。脚本支持 `--system`（默认路径 `/opt/ayana`）
与 `--user`（默认路径 `~/.local/share/ayana`）。

## 3. 目录布局

```text
/opt/ayana/
├── app/       # 程序代码（发行包）
├── config/    # config.json 与 secrets.json（0600，不入库）
├── data/      # SQLite 数据库、日志、一次性口令文件
└── backups/   # 每次升级前的自动快照
```

## 4. 首次注册

安装完成后终端会显示服务状态与访问方式，并在数据库同目录生成一次性注册令牌
`setup-admin.token`（0600）。远程安装时先建立 SSH 转发：

```bash
ssh -N -L 6200:127.0.0.1:6200 user@服务器
```

浏览器打开 `http://127.0.0.1:6200`，用令牌注册管理员账号，随后设置监控地址。

## 5. 升级与回滚

```bash
bash deploy/ayana-setup.sh update    # 在 app/ 目录内
bash deploy/ayana-setup.sh rollback  # 回到上一次快照
bash deploy/ayana-setup.sh status
bash deploy/ayana-setup.sh health
```

升级前安装器会确认 Web 已停止、备份数据库与配置，再替换代码并重启服务。
回滚使用最近一次快照（`backups/LAST`）。

## 6. 常见问题

- **依赖缺失**：`bash ayana-bootstrap.sh --check` 只检查不改动，列出缺失项。
- **端口被占用**：改 `config.json` 的 `http_port` 后重启服务。
- **忘记管理口令**：在服务器执行
  `python -m ayana.main --reset-admin-password config/config.json`，
  口令写入一次性文件，登录后立即修改并删除该文件。
