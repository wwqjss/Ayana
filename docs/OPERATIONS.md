# 运维手册

适用于 **Ayana v0.10.5**（无 Agent 发行版），系统路径以默认安装为例。

## 日常使用

“事件”追踪故障与恢复证据，“资源”展示主机与业务检查健康，“通知”管理推送渠道与发件箱。
核对结果时应同时查看事件时间线、当前故障代次和恢复依据。

- 同一主机可能有关联的多个事件，按故障代次区分复发。
- 手动关闭事件不会伪造恢复：无恢复证据时结局为“未证实恢复”。
- 恢复结论需要与当前目标、故障类型和代次匹配的检查或指标采样证据。

## 核对恢复

| 显示内容 | 含义 | 建议动作 |
| --- | --- | --- |
| 事件 open / watching | 告警已消失，等待恢复证据 | 查看事件的恢复证据面板 |
| 已恢复（证据已确认） | 检查或指标采样证明目标恢复 | 无需操作 |
| 已关闭（未证实恢复） | 人工关闭，没有绿色证据 | 如需结论请补充检查或重新打开 |
| 需要人工 | 证据被否决或来源隔离 | 按提示处理后手动关闭 |

## 告警接入

Alertmanager 两种接入方式并存：

1. **拉取**：配置 `alertmanager_url`，后台每 60 秒拉取 `/api/v2/alerts` 对账。
2. **推送**：把 Ayana 的 webhook 路径（默认 `/hooks/alertmanager`）配置为
   Alertmanager receiver。

业务检查异常、外部事务超时/漏跑和节点失联同样进入事件与推送。

## 机器人命令（受控查询）

QQ / 企业微信机器人命令直接查询数据库与监控服务，不经过任何模型：

```text
@Ayana /ping        存活
@Ayana /health      自身状态
@Ayana /help        帮助
@Ayana /status      资产与事件总览
@Ayana /asset [id]  资产详情
@Ayana /incident [id]  事件详情
```

仅配置的管理员（`admin_qq` / `admin_wecom_users`）可执行查询命令。
另支持关键词触发：`紧急呼叫`、`设置`、`AYANA-WATCH-PING <request_id>`（节点守望探针）。

## 备份与恢复

升级前安装器自动快照到 `backups/`（含数据库、配置与代码）。手工备份至少保留：

- `data/ayana.db` 及 `-wal`/`-shm`（停止服务后复制，或用 SQLite backup）
- `config/config.json` 与 `config/secrets.json`（丢失密钥无法解密已存凭据）

## 故障排查

| 现象 | 排查 |
| --- | --- |
| Web 打不开 | `systemctl status ayana`；`journalctl -u ayana -n 60` |
| 告警没进事件 | 检查 Alertmanager 拉取状态（Web 总览的 sources）与 webhook 路径 |
| 通知没发出 | Web「通知 → 发件箱」查看失败原因与重试状态 |
| 检查总是 unknown | 该资产是否登记 SSH 端点与凭据；用「连接」页的连接测试核对 |
| ready 返回 not ready | `/ready` 的 checks 列出 DB/schema 依赖；外部依赖降级不影响 ready |
