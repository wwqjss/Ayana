# Ayana

Ayana 是一个以事件为中心的监控告警工作台。接入 Alertmanager 或原生业务检查后，
事件自动收敛、核对恢复证据并通过多渠道推送；主机连接、账号组与审计由 Ayana 管理。

本版本为无 Agent 发行版：只保留监控、告警与推送能力，不包含任何大模型调用、
自动处置或交互式终端。

当前发布版本：**v0.10.7**。

```text
告警 / 业务检查 / 外部事务上报 / 节点心跳
                ↓
        事件与故障代次收敛
                ↓
     恢复证据核对（检查 / Prometheus 采样）
                ↓
   多渠道推送（QQ / 企业微信）+ 执行台账 + 审计
```

| 功能 | 你可以做什么 |
| --- | --- |
| 事件与告警 | 接入 Alertmanager 或原生业务检查，追踪故障、复发代次与恢复依据 |
| 业务检查 | 端口监听、服务状态、进程、HTTP 等周期检查，异常自动生成事件 |
| 资源监控 | 对接 Prometheus 指标与告警规则；一键管理 node-exporter |
| 外部事务 | 业务侧按 Token 上报运行结果，支持心跳/计划漏跑与超时检测 |
| 节点守望 | 多节点心跳互探，失联告警 |
| 消息推送 | 多渠道通知（QQ / 企业微信），发件箱重试与消息记录 |
| 受控查询 | QQ / 企业微信机器人命令（/status、/asset、/incident），直接查库，不经过任何模型 |
| SSH 账号组 | 设置全局默认组；探针执行权限由目标服务器账号和 sudo 决定 |
| 主机与凭据 | 管理连接、主机指纹、凭据、端口检查与服务检查 |

命令执行成功与故障恢复分别记录。恢复结论需要匹配目标、故障类型和当前代次的证据；
写结果不明确时按实际检查给出原因与下一步，不会盲目重放命令。

## 安装

在使用 systemd 的 Linux 服务器上复制执行以下命令。脚本会先询问安装方式，
再准备所需依赖、安装并启动程序：

```bash
curl -fsSL https://raw.githubusercontent.com/wwqjss/Ayana/main/deploy/bootstrap.sh -o ayana-bootstrap.sh &&
bash ayana-bootstrap.sh --system
```

脚本支持 apt、dnf 或 yum，要求系统软件源能提供 Python 3.11+。
新安装会将项目文件集中在一个根目录：

```text
/opt/ayana/
├── app/       # 程序代码（发行包）
├── config/    # config.json 与 secrets.json（不入库）
└── data/      # SQLite 数据库、日志、一次性口令文件
```

安装完成后，终端会显示服务状态、访问方式和首次注册令牌的位置。
在远程服务器安装时，按输出提示建立 SSH 转发，再用本机浏览器打开
`http://127.0.0.1:6200`。

## 配置

参考 `config.example.json`。秘密（机器人 Token、web pepper、加解密密钥）
放 `secrets.json` 或 `AYANA_*` 环境变量，不入库。详见
[docs/CONFIGURATION.md](docs/CONFIGURATION.md)。

## 开发

```bash
python -m venv .venv && .venv/bin/pip install -e . pytest
.venv/bin/python -m pytest tests -q
python -m ayana.main            # 本地启动（读取 ./config.json）
```

监控必配检查可通过 `required_checks` 注入，格式见 docs/CONFIGURATION.md。

## 许可

见 [LICENSE](LICENSE)。
