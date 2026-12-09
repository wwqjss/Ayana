# 配置说明

适用于 **Ayana v0.10.5**（无 Agent 发行版）。系统安装路径以安装器默认值为例；自定义路径时请对应替换。

## 配置放在哪里

| 位置 | 内容 |
| --- | --- |
| `/opt/ayana/config/config.json` | 监听地址、数据路径、监控接入设置 |
| `/opt/ayana/config/secrets.json` | 认证、加密和渠道所需的秘密 |
| `/opt/ayana/data/ayana.db` | 主机、账号组、事件、检查结果、通知发件箱、审计及 Web 设置 |

安装器生成初始配置和秘密，已有秘密不会被覆盖。备份时应同时保留数据库和对应的秘密文件：丢失加密密钥会影响已保存凭据的解密。

启动态配置的优先级为：受支持的秘密环境变量 `AYANA_*` → `secrets.json` → `config.json` → 内置默认值。并非任意配置项都支持环境变量；支持列表见 `ayana/config.py` 的 `SECRET_KEYS`。

Web 保存的监控地址与账号组选择存于数据库 meta 表。后续请在对应页面修改，避免把配置文件当作这些运行态设置的唯一来源。

## 主要配置项

| 键 | 说明 |
| --- | --- |
| `http_host` / `http_port` | Web 监听地址与端口（默认 127.0.0.1:6200） |
| `ws_host` / `ws_port` / `ws_path` | OneBot QQ 机器人反向连接监听 |
| `db_path` | SQLite 数据库路径 |
| `prometheus_url` | Prometheus 地址；可在 Web 设置中覆盖 |
| `alertmanager_url` | Alertmanager 地址；为空则不主动拉取告警 |
| `alertmanager_webhook_path` | Alertmanager webhook 接收路径 |
| `admin_qq` | QQ 管理员账号（机器人命令权限） |
| `admin_wecom_users` | 企业微信管理员 userid 列表 |
| `required_checks` | 部署方要求存在的检查（见下文） |
| `node_watch` | 节点守望心跳收发配置 |
| `prometheus_config` | Prometheus 配置管理（本地目录或 SSH 资产） |

## 秘密项（secrets.json / AYANA_* 环境变量）

| 键 | 用途 |
| --- | --- |
| `onewbot_token` | OneBot QQ 机器人 token |
| `webhook_token` | webhook 校验 |
| `web_auth_pepper` | Web 口令哈希 pepper（务必独立设置） |
| `totp_encrypt_key` | TOTP 密钥加密 |
| `notify_channel_key` | 通知渠道凭据加密主密钥 |

可用 `scripts/gen-secrets.py` 生成随机秘密（不覆盖已有文件）。

## required_checks

`required_checks` 声明部署方要求存在的检查项；缺失或数据不足时主机健康显示“数据不足”而不是“正常”：

```json
{
  "required_checks": {
    "demo-web": [
      {"kind": "port", "name": "http-80", "port": 80, "protocol": "tcp"}
    ]
  }
}
```

## 通知渠道

QQ 走 OneBot 反向连接（`ws_port`）。企业微信智能机器人在 Web「通知」页配置
bot_id/secret；发现的群/单聊目标可在页面勾选后作为推送目标。告警发生与恢复
自动进入发件箱，按渠道独立重试。
