# Ayana 功能模块地图与「只观测」裁剪交接

> 用途：把 Ayana v0.9.1 裁成 **只保留监控 / 告警 / 审计** 的只读观测台，彻底去掉 **命令执行** 与 **主机读取** 能力。
> 本文是交接给改造者的模块地图 + 裁剪清单，坐标均为 `file:line` 实测值，可直接跳转。
> 调研基线：commit `591e00b`（main）。

---

## 0. 一句话结论

Ayana 的**监控 / 告警 / 审计链路本身是干净的**（纯 HTTP + SQLite），可以整体保留；**执行与读取能力集中在 5 个底层闸门和 1 条 Agent 运行时服务上**，摘除路径清晰。

但有一个必须先拍板的耦合：**原生业务检查（`checks.py`）的三类检查全部走 SSH 只读命令**，所谓的「端口检查」其实是远端执行 `ss -lnt`，不是本机 TCP 探测。只要「读取能力」按字面全禁，原生检查就必须一并停掉或改写，监控数据源退化为 **Prometheus + Alertmanager**（外加可选的节点守望 HTTP 心跳）。

---

## 1. 系统形态

### 1.1 两个 systemd 服务

| 服务 | 启动命令 | 作用 | 裁剪后 |
| --- | --- | --- | --- |
| `ayana.service` | `python -m ayana.main <config>` | Web 控制台 + HTTP/WS 接入 + 全部后台循环 | **保留**（需裁掉内部执行循环） |
| `ayana-agent-runtime.service` | `python -m ayana.agent_runtime <config>` | MiMo/tmux 原生会话运行时，或 lite 值班 worker | **整体下线** |

- 单元文件：`deploy/ayana.service`、`deploy/ayana-agent-runtime.service`；安装器枚举见 `deploy/installation.py:35`（`UNITS`）。
- 入口：`ayana/main.py:1250` `cli()` → `amain()` `main.py:1151` → `App` `main.py:136`；运行时侧 `ayana/agent_runtime.py:34` `run()`、`:114` `main()`。
- 单实例锁：`ayana/instance.py:11`。

### 1.2 端口

| 端口 | 配置键 | 用途 | 裁剪后 |
| --- | --- | --- | --- |
| 6200 | `http_host/http_port` | Web 控制台 + REST + webhook | **保留** |
| 6199 | `ws_host/ws_port` | OneBot 反向 WS（QQ 机器人） | 保留（保留通知能力时） |
| 6290 | `mimo_serve_port` | MiMoCode serve | **下线** |
| 6291 | `agent_tui_proxy_port` | Agent 终端代理 | **下线** |

### 1.3 规模

- HTTP 路由 **217 条**（`ayana/web.py:188-423`，注册方式 `app.router.add_*`），另有 `/ws`（OneBot）与 `agent_tui.py:268` 的 catch-all 代理。
- SQLite 表 **60+**（`ayana/db.py`，`CREATE TABLE` 全集见 db.py:39-1394）。
- 源码 `ayana/` 下 **80 个模块**，其中 `web.py`（28 万字符）、`promconfig.py`（12 万）、`mcp_tools.py`（7.8 万）是三大巨型文件。

---

## 2. 功能模块地图（六域）

图例：**留** = 保留；**裁** = 摘除/封死；**混** = 部分保留，需拆分。

### 域 A｜监控数据采集

| 模块 | 职责 | 关键入口 | SSH? | 去留 |
| --- | --- | --- | --- | --- |
| `prom.py` | Prometheus HTTP 客户端（query/query_range/targets/alerts，带熔断） | `PromClient` :20、`query`:73、`query_range_raw`:142、`evaluate_recovery_samples`:370 | 无 | **留** |
| `monitor.py` | 主机资源监控（CPU/内存/磁盘/网络，阈值 ok/warn/bad/no_data/collect_error） | `HostMonitor` :100、`host_overview`:221、`hosts_status`:483 | 无 | **留** |
| `health.py` | 健康语义（healthy/degraded/unhealthy/unknown/stale） | `REQUIRED_CHECKS`:18、`asset_health`:200、`system_health_ratio`:434 | 无 | **留** |
| `business.py` | 只读业务观测聚合（Prom 指标 + 检查结果 → 健康视图） | `host_health_view`:194、`native_check_items`:133 | 无 | **留**（原生检查项会恒空） |
| `dashboards.py` | 面板定义持久化与渲染（明示 "Rendering never runs commands"） | `Dashboards`:36、`render`:170、`evaluate`:123 | 无 | **留** |
| `workspace_status.py` | 工作台关注项汇总 + monitoring_summary | `attention_items`:16、`monitoring_summary`:73 | 无 | **留**（执行台账恒空后可简化） |
| `promconfig.py` | Prometheus 配置可视化管理（targets/rules/file_sd、promtool 校验、热重载、node_exporter 安装） | `build_prom_config_service`:2913、`SSHConfigFS`:727、`node_exporter_status`:2002、`install_exporter`:2310 | **混** | **混**：本地目录模式留；SSH 远端读写与 node_exporter 装/启停 **裁** |
| `checks.py` | 原生业务检查（端口/服务/受限命令），失败→告警 | `CheckService`:369、`run_one`:550、`build_tokens`:252、`check_recovery_evidence`:326 | **是** | **裁 / 改写**（见 §4.1） |
| `nodewatch.py` | 实例间 HTTP 心跳 + 失联调查 + 告警 | `NodeWatchService`:167、`watch_tick`:642、`sign/verify_payload`:131/:138 | 无（纯 aiohttp + HMAC） | **留** |

### 域 B｜告警接入与工单

| 模块 | 职责 | 关键入口 | SSH? | 去留 |
| --- | --- | --- | --- | --- |
| `alertmanager.py` | Alertmanager webhook 接收 + 状态对账（source_state / last_seen / 最终判断三分离） | `AlertIngest`:247、`ingest_webhook`:452、`reconcile`:568、`upsert_episode`:114 | 无 | **留** |
| `incidents.py` | Incident 工单统一收敛（reconcile 唯一入口、复发代次、恢复证据门） | `IncidentService`:39、`upsert_from_episode`:62、`reconcile`:867、`close_manual`:618、`set_need_human`:658 | 无 | **留**（恢复证据源需调整，见 §4.3） |
| `watchdog.py` | 停滞工单巡检（超时无进展 → 重踢恢复证据门 + 通知） | `Watchdog`:34、`sweep`:97、`_reverify`:128 | 无 | **留** |

Webhook 路径：`POST /hooks/alertmanager`（`alertmanager_webhook_path`，默认 `/hooks/alertmanager`），Bearer `webhook_token` 认证，处理器 `web.py:5600`。后台对账 `_bg_reconcile`（`main.py:830`）。

### 域 C｜通知

| 模块 | 职责 | 关键入口 | 去留 |
| --- | --- | --- | --- |
| `notify.py` | 通知 outbox（事件 → 每启用渠道一条、独立重试、补偿） | `Notifier`:41、`enqueue`:98、`on_event`:358、`flush`:497 | **留** |
| `notify_channels.py` | 渠道注册 / 凭据 AES-GCM 加密 / 发送（qq、wecom、wecom_aibot、webhook） | `ChannelStore`:469、`send`:885、`encrypt_secret`:222 | **留** |
| `notification_obligations.py` | 人工通知义务记账（awaiting_approval） | `NotificationObligations`:20 | **留**（当前仅 tests 引用，生产未装配） |
| `messagelog.py` | 消息记录（入站/出站可观测性） | `MessageLog`:34、`record`:38、`list_messages`:223 | **留** |
| `msgentry.py` | QQ/企微统一消息入口解析（唤醒词/斜杠命令/受控命令分类） | `parse_entry`:144、`classify_command`:246 | **留**（仅文法；执行侧已 PERM-15 退役） |
| `qqbot.py` / `wecom_bot.py` / `wecom_aibot.py` / `onewbot.py` | 各渠道机器人接入 | — | **留**（其中 `/investigate` 等触主机命令裁掉） |

> 注：`notify_channels.py:20` 借用了 `transport.is_blocked_ssrf_host` 做 URL 校验，**不是 SSH**。改造时把该纯函数挪出 transport 即可，不必连坐删除。

### 域 D｜审计

审计是**三件套**，全部无 SSH，整体保留：

1. **`audit_log` 表**（`db.py:167`）+ 统一写入口 `Database.audit()`（`db.py:1626`）。字段：`at / actor_type / actor_id / entry / asset_id / object_id / action_id / detail_json / decision_id / incident_id / channel`。
2. **`message_log` 表**（`db.py:614`，v10 迁移）→ `messagelog.py`。
3. **Web 路由**：`GET /api/audit`（`web.py:3464`，SELECT `web.py:3490`）、`GET /api/messages{,/{mid}}`、`GET /api/notifications`、`GET /api/notify/outbox`、`GET /api/executions`（只读执行台账）。

审计写入方遍布：`web.py`（登录 :694、渠道测试 :4469、SSH 操作 :2820/:2961）、`transport.py:358-548`、`credentials.py:233-293`、`notify_channels.py:597/744/815/846`、`incidents.py:714`、`db.py:1305/1367/1641`。`backup.py:23-29` 将 `audit_log` 列为关键备份表。

> **注意**：裁掉执行能力后，`transport.py` / `credentials.py` 的审计写入点会随之消失。若希望「谁试图执行过什么」也有审计，应保留 fail-closed 拒绝路径上的审计写（`mcp_tools._audit_write` 的 `rejected_readonly` 模式是现成范本，见 `mcp_tools.py:841/1156/1394`）。

### 域 E｜知识 / 备份 / 报告

| 模块 | 职责 | 关键入口 | 去留 |
| --- | --- | --- | --- |
| `knowledge.py` | 知识库（Markdown 事实源，SQLite 仅索引） | `KnowledgeBase`:244、`upsert`:497 | **留** |
| `backup.py` | SQLite 在线备份 / 隔离恢复校验 | `create_backup`:40、`restore_rehearsal`:99 | **留** |
| `task_reports.py` | 幂等任务报告（执行/恢复事实由账本核对） | `TaskReports`:25、`submit`:56 | **留**（简化：执行条目恒空） |
| `runbook.py` | 确定性规则 / 前置判据 | `check_preconditions`:60 | **留** |
| `verify_profiles.py` | 恢复验证契约 | `recovery_evidence_contract`:165 | **留** |
| `formspec.py` | 表单规格 | — | **留** |
| `fmt.py` / `ntsafe.py` | 格式化 / Windows 安全 | — | **留** |
| `config.py` / `db.py` / `auth.py` / `settings_admin.py` | 配置、库、认证、设置中心 | — | **留**（通用基础设施） |

### 域 F｜执行 / 读取 / Agent（裁剪对象）

| 模块 | 职责 | 关键入口 | 去留 |
| --- | --- | --- | --- |
| `transport.py` | **SSH 执行核心** | `SSHTransport.probe`:627（read）、`exec`:630（write）、`exec_shell`:633（绕过 token 元字符检查）、`send_file`:812、`resolve_exec_channel`:947 | **裁执行面**，保留 `is_blocked_ssrf_host`:59、`fetch_host_key`:205 |
| `terminal.py` | Web 交互式 SSH 终端（PTY） | `TerminalService.create`:240、`TerminalSession.connect`:117、`run_cmd_probe`:412 | **裁** |
| `credentials.py` | SSH 凭据加密库 | `CredentialStore`:197、`generate_keypair`:60、`deploy_public_key`:111（向远端推公钥 = 写主机） | **裁** |
| `exec_facts.py` | 执行结果分类、不可逆命令识别 | `classify_exec_result`:175、`looks_irreversible`:137 | 元数据，随执行链下线 |
| `readonly_commands.py` | 只读命令语法白名单 | `readonly_command`:79、`validate_probe_tokens`:222 | 随执行链下线（无独立价值） |
| `write_observer.py` / `write_reconcile.py` | 写结果只读核对 / docker pull 类安全观察 | `reconcile_write_results`:181 / `observe_host_write`:88 | **裁**（写没了就没得核对） |
| `ops_constraints.py` | 可编辑软约束提示词 | `OpsConstraints`:36 | 随 Agent 下线 |
| `agent_authority.py` | 会话权威（生命周期 + 接管租约） | `resolve_authority`:22（**:47 硬编码 `access_mode:"readwrite"`**）、`reset_controls`:66 | 随 Agent 下线 |
| `agent_work_scope.py` | 写范围锁（防并发/防越单） | `claim_target`:179、`claim_incident`:202 | 随 Agent 下线 |
| `agent_activity.py` / `agent_query.py` / `agent_state.py` | 工具事实投影 / NL→PromQL / 首页六态 | — | `agent_query`（纯 PromQL）可留，其余随 Agent 下线 |
| `agent_runtime.py` / `agent_mode.py` / `agent_tui.py` | MiMo/tmux 进程生命周期、模式、终端代理 | `run`:34、`agent_mode`:7、`AgentTuiManager` | **裁** |
| `native_turns.py` / `duty_session.py` / `session_bridge.py` | turn 准入、会话生命周期、Incident↔Session + 写台账 | `duty_session`:42、`claim_write`:528、`adjudicate_write`:805 | **裁** |
| `auto_investigate.py` / `investigation.py` | 无人值守调查调度 / 只读调查 | `AutoInvestigator`:118、`InvestigationService`:251（probe :281 经 SSH） | **裁**（或保留纯 Prom 调查，见 §5） |
| `lite_agent.py` / `lite_worker.py` | 无头模型循环 / 轻量值班 worker | `LiteAgentRunner`:228、`LiteInvestigator`:70、`LITE_TOOLS`:26-29 | **裁** |
| `llm.py` | 可选 LLM 分析客户端 | `LLMClient`:37 | 可留（纯出站 HTTPS，用于告警摘要） |
| `mcp_server.py` / `mcp_tools.py` | stdio MCP 服务 / 工具注册与分发 | `McpStdioServer`:119、`TOOL_SPECS`:71-486、`host_exec`:812 | **裁执行工具**，或整体下线 |
| `mimo_serve.py` / `mimo_session.py` / `mimo_admin.py` / `mimo_runtime_config.py` | MiMoCode 服务器、子进程会话、模型供应商 | `MimoServeManager`:288、`READONLY_TOOLS`:52-57 | **裁** |
| `ram.py` | 阿里云 RAM 多账号接入 | — | **裁**（云写权限，与「只观测」冲突） |
| `exttx.py` | 外部事务上报 / Token | — | **留**（纯 HTTP 上报 + DB） |
| `ops_loop.py` | 退役调度器遗留状态 | `close_recovered`:32 | 遗留，可清理 |

---

## 3. 能力分界：保留 vs 摘除

### 3.1 保留（监控 / 告警 / 审计）

```
数据源      Prometheus HTTP（prom.py / monitor.py）· Alertmanager webhook（alertmanager.py）
            节点守望 HTTP 心跳（nodewatch.py）· 外部事务上报（exttx.py）
工单        incidents.py（收敛 / 复发代次 / 恢复证据门）· watchdog.py（停滞巡检）
通知        notify.py · notify_channels.py · messagelog.py · msgentry.py · qqbot/wecom_*
审计        audit_log 表 + Database.audit() · message_log 表 · /api/audit · /api/messages
展示        web.py（总览 / 资源 / 工单 / 面板 / 审计 / 设置）· dashboards.py · health.py
            business.py · workspace_status.py · knowledge.py · backup.py · task_reports.py
基础设施    config.py · db.py · auth.py（admin/viewer + TOTP）· settings_admin.py · instance.py
```

### 3.2 摘除（执行 / 读取 / 终端 / Agent）

```
执行通道    transport.py（probe/exec/exec_shell/send_file）· terminal.py · credentials.py
            write_observer.py · write_reconcile.py · exec_facts.py · readonly_commands.py
主机读取    checks.py（三类检查全走 SSH）· promconfig.py 的 SSHConfigFS / node_exporter 管理
            investigation.py 的 probe
Agent       agent_runtime / agent_tui / agent_mode / agent_authority / agent_work_scope
            duty_session / session_bridge / native_turns / auto_investigate
            lite_agent / lite_worker / ops_constraints
MiMo 运行时 mimo_serve / mimo_session / mimo_admin / mimo_runtime_config
工具面      mcp_tools 的 host.exec、ram.exec、config.prom_target_*、config.check_*、session.*
            （或整体下线 mcp_server.py）
云          ram.py（阿里云 RAM，含云写）
服务        ayana-agent-runtime.service 整体；端口 6290 / 6291
```

### 3.3 MCP 工具全集与去留

`mcp_tools.py:71-486` `TOOL_SPECS`（26 个）+ `tool_catalog.py` 的 `tools.search`/`tools.call` + `task_reports.REPORT_SPEC` + `DASHBOARD_SPECS`（4 个）= **共 33 个工具**：

| # | 工具 | 性质 | 去留 |
| --- | --- | --- | --- |
| 1 | `host.exec` | **读+写主机（SSH）** | 裁 |
| 2 | `metrics.query` | 读 Prometheus | 留 |
| 3 | `incident.list` | 读 | 留 |
| 4 | `incident.get` | 读 | 留 |
| 5 | `incident.note` | 写元数据 | 留 |
| 6 | `incident.close` | 写元数据 | 留 |
| 7 | `knowledge.query` | 读 | 留 |
| 8 | `knowledge.get` | 读 | 留 |
| 9 | `knowledge.upsert` | 写元数据 | 留 |
| 10 | `asset.list` | 读 | 留 |
| 11 | `session.get` | 元数据 | 裁（会话没了） |
| 12 | `session.write_ops` | 元数据 | 裁 |
| 13 | `session.claim` | 写元数据 | 裁 |
| 14 | `session.remote` | 写元数据（派模型） | 裁 |
| 15 | `ops.constraints` | 元数据 | 裁 |
| 16 | `ops.loop_status` | 元数据 | 裁 |
| 17 | `config.prom_target_add` | **写配置（SSH/文件写）** | 裁 |
| 18 | `config.prom_target_update` | **写配置** | 裁 |
| 19 | `config.prom_target_delete` | **写配置** | 裁 |
| 20 | `config.check_list` | 读 | 裁（随 checks） |
| 21 | `config.check_add` | 写配置 | 裁 |
| 22 | `config.check_update` | 写配置 | 裁 |
| 23 | `config.check_delete` | 写配置 | 裁 |
| 24 | `ram.capabilities` | 元数据 | 裁 |
| 25 | `ram.query` | 读云 | 裁 |
| 26 | `ram.exec` | **写云** | 裁 |
| 27 | `tools.search` | 元数据 | 留 |
| 28 | `tools.call` | 元数据 | 留 |
| 29 | `task.report` | 写元数据 | 留（简化） |
| 30 | `dashboard.list` | 读 | 留 |
| 31 | `dashboard.upsert` | 写元数据 | 留 |
| 32 | `dashboard.remove` | 写元数据 | 留 |
| 33 | `dashboard.preview` | 读 | 留 |

**裁后工具面 = 16 个**：`metrics.query`、`incident.list/get/note/close`(4)、`knowledge.query/get/upsert`(3)、`asset.list`、`tools.search/call`(2)、`task.report`、`dashboard.list/upsert/remove/preview`(4)。

受管变更集 `_MANAGED_MUTATIONS`（`mcp_tools.py:453-458`）= `incident.note/close`、`knowledge.upsert`、`session.remote`、`config.prom_target_*`、`config.check_*`、`ram.exec`。分发表 `mcp_tools.py:599-631`。

---

## 4. 监控链被迫依赖执行能力的 4 个耦合点（改造必看）

这是本次裁剪**唯一会让监控功能受损**的地方，请改造者优先决策。

### 4.1 `checks.py`：三类检查全部走 SSH

`CheckService.run_one`（`checks.py:550`）→ `transport.probe`（`:559`）→ `resolve_exec_channel`（`transport.py:947`，SSH 优先）。

| 检查类型 | 实际命令（`build_tokens` `checks.py:252`） | 误解澄清 |
| --- | --- | --- |
| **端口检查** | 远端执行 `ss -lnt sport=:N`（:255-261） | **不是** Ayana 侧 TCP 探测，是 SSH 只读命令 |
| **服务检查** | 远端执行 `systemctl is-active`（:262-266） | 需 SSH |
| **命令检查** | 校验后自定义 argv（:267-269） | 需 SSH |

装配点：`main.py:417` `CheckService(self.db, self._checks_transport())`，`_checks_transport` 在 `main.py:527`。

**三选一，请拍板（见 §8）：**
- **A. 整体停用**：监控数据源 = Prometheus + Alertmanager。最干净，符合「零读取」。
- **B. 改写为本机探测**：端口检查改成 Ayana 进程本地 TCP connect（不需要 SSH，也不算「主机读取」）；服务检查与命令检查删除。工作量小，保留一部分业务检查价值。
- **C. 保留 SSH 只读**：不推荐——与「去掉读取能力」目标直接冲突。

> 唯一免 SSH 的部分：`check_recovery_evidence`（`checks.py:326`）只读 `check_results` 表。

### 4.2 `promconfig.py`：SSH 模式与 node_exporter 管理

- `SSHConfigFS`（:727）读写远端 `/etc/prometheus`（exec :762/780/808、send_file :2385）
- `node_exporter_status`（:2002）/ `install_exporter`（:2310）/ `control`：`transport.exec` 跑 systemctl/docker/python3 写 unit
- `LocalExecTransport`（:2855）：本机 exec（:2909）

**免 SSH 部分可留**：本地目录模式（`prometheus_config.ssh_asset_id=""`）、HTTP probe 目标管理（`_add_http_probe` :1283）、promtool 校验、热重载（本地）。
**必须裁**：`SSHConfigFS`、node_exporter 全套（`node_exporter.manage` 能力、`web.py:5410-5420` 的 install/control/adopt/detect 路由）、`LocalExecTransport`。

### 4.3 `incidents.py` 恢复证据链

`incidents.py:311` 懒 import `checks.check_recovery_evidence`、`:415` import `prom.evaluate_recovery_samples`。函数本身免 SSH，但 **service/port 绿判依赖 `checks` 产出的 `check_results`**。

裁掉 checks 后：恢复判定退化为 `no_contract`，只剩 Prometheus 证据。`verify_profiles.recovery_evidence_contract`（:165）需要相应调整契约描述，避免界面显示「有验证契约」但实际永不满足。

### 4.4 `main.py` 装配点（执行能力进入监控链的两个入口）

- `main.py:411` `build_prom_config_service(transport=ssh_transport)`
- `main.py:417` `CheckService(self.db, self._checks_transport())`

其余弱耦合可安全剥离：
- `notify_channels.py:20` 借 `transport.is_blocked_ssrf_host`（仅 URL 校验）→ 抽成纯函数
- `llm.py:16` 同上
- `msgentry.py` / `readonly_commands.py` 是纯语法白名单，不接触主机
- `workspace_status.py` / `task_reports.py` 读执行账本（`session_write_ops` / `actions`），裁掉执行后恒空，逻辑可简化

---

## 5. 现有开关盘点（能用的 / 半死的 / 缺失的）

**结论先行：现在没有「禁用执行」的全局开关，必须新增。** 但有三道现成机制可以复用。

### 5.1 现成可复用

| 机制 | 位置 | 现状 |
| --- | --- | --- |
| **人类角色 `viewer`** | `access.py:45-58` `_role()`、`:70-72` | web 用户只有 `admin` / `viewer`；viewer 拒写（`admin_required`）。**但 viewer 仍可读主机**（SSH 只读能力不受角色限制） |
| **能力目录 `kind=read\|write`** | `capabilities.py:14-27`、`CAPABILITIES`:59 | 固定 25 个能力，`assert_within_ceiling`:395 只认源码内注册项。read 14 个 / write 11 个（含 `shell.interactive`:303） |
| **`OpsContext.readonly`** | `mcp_tools.py:60` | **真正生效的只读闸门**。`:833-863` 拒写并只走 read 通道；`:1389` `_require_write_mode` 拒绝全部受管变更；`:1155/:1175/:1247/:1334` 逐工具拒。来源：`AYANA_MCP_READONLY=1`（`mcp_server.py:78`）、`mimo_session.readonly_env`（:81-116）、`lite_worker` `ctx.readonly = not closed_loop`（:90/:397） |

### 5.2 半死开关（重要陷阱）

`mcp_tools.py:508`：
```python
scoped.readonly = self.ctx.readonly or authority["access_mode"] == "readonly"
```
这行**确实在消费 `access_mode`**。但 `agent_authority.resolve_authority`（`agent_authority.py:47`）**硬编码返回 `"access_mode": "readwrite"`**：

```python
return {"session_id": session_id, "access_mode": "readwrite", "approval_mode": "automatic",
```

docstring（:25）明说：「三档只读/审批权限已删除（PERM-03），能力范围由 SSH 账号组决定」。

同时 DB 里仍留着半死字段：`duty_sessions.access_mode`（`db.py:1148`，默认 `'readonly'`）、`override_access_mode`（:1149）、`agent_settings.auto_access_mode`（`'readonly'|'readwrite'`，`duty_session.py:74`），Web/agent_tui 仍在写它们（`agent_tui.py:559/585`）但 **authority 不再消费**。

> **给改造者的提示**：如果只是想快速验证效果，把 `agent_authority.py:47` 改成返回 `"readonly"`，MCP 全部受管变更 + `host.exec` 写路径会立刻 fail-closed。但这条**不够**——Web 终端、SSH 连通测试/凭据部署、checks 的 SSH probe、promconfig 的 SSH 写、node_exporter 管理**都不走这个闸门**。

### 5.3 其他配置开关

| 键 | 位置 | 效果 | 是否够用 |
| --- | --- | --- | --- |
| `agent_mode=lite` | `agent_mode.py:7`、`web.py:1043` `_require_mimo_mode` | 封掉聊天/原生终端/人工会话（409） | 否——`ws_terminal`（`web.py:4902`）只查会话权限，不受此门控；SSH/检查完全不受影响 |
| `agent_tui_enabled=false` + `mimo_serve_external=true` | `main.py:689-694` | Web 不拉起 TUI/serve | 仅砍 Agent 运行时 |
| `auto_investigate.enabled=false` | `config.example.json` | 停自动调查闭环 | 仅砍 Agent |
| `prometheus_config.ssh_asset_id=""` | `promconfig.py` | promconfig 走本地目录，不走 SSH | 是，**建议保留** |
| `required_checks={}` | `health.py:23` | 不设必需检查 | 与执行无关 |

### 5.4 DB 设置（`agent_settings` 表，`web.py:2362`）

可写键仅 3 个：`archive_delay_sec`、`watchdog_interval_sec`、`ssh_default_group`。迁移遗留（`duty_session.py:79`）：`auto_access_mode`、`auto_approval_mode`、`manual_approval_default`、`require_human_approval`、`ssh_investigate_role`、`ssh_execute_role` —— **均已退役，不要再复用**。

---

## 6. 建议改造路径

### 6.1 原则：在 4 个底层 choke point 做 fail-closed，而不是只删上层工具

只删上层路由/工具会留旁路（Web 终端、SSH 测试、checks、promconfig 各自直连 transport）。**必须在底层统一拒绝**：

| # | Choke point | 位置 | 拦什么 |
| --- | --- | --- | --- |
| 1 | `resolve_exec_channel` | `transport.py:947` | 所有「解析出一条执行通道」的调用（checks、promconfig、investigation、write_reconcile、mcp） |
| 2 | `SSHTransport._run_command` | `transport.py:675`（`_run`:664） | 直接 SSH 下发（probe/exec/exec_shell 全走这里） |
| 3 | `TerminalService.create` | `terminal.py:240` | Web 交互终端 |
| 4 | `CheckService.run_one` | `checks.py:550` | 原生检查探测 |

在每处检查一个全局开关（建议新键 `observe_only: true`，或复用 `agent_settings` 新增键 `execution_disabled`），命中即 **fail-closed 并写一条 `audit_log`**（照抄 `mcp_tools._audit_write(..., "rejected_readonly", ...)` 的模式，`mcp_tools.py:841`）。

### 6.2 摘除清单（按优先级）

1. **`mcp_tools.host.exec`**（`mcp_tools.py:73-96`、实现 `:812-1003` `_controlled_write`）→ 从 `TOOL_SPECS` 与分发表（`:606`）摘除，或在 `_call` 直接拒绝。
2. **Web 终端**：`terminal.py` 全模块 + `web.py:264-267/340-341/1830-1886/2016/4902`（`ws_terminal`、`ws_agent_terminal`）+ `main.py:341` `TerminalService`。
3. **`transport.py` 执行面**：`probe`/`exec`/`exec_shell`/`send_file`（:627-812）、`resolve_exec_channel`(:947)。**保留** `is_blocked_ssrf_host`(:59)、`fetch_host_key`(:205)。
4. **`checks.py` 原生探测**（按 §4.1 决策处理）+ `config.check_*` 工具（`mcp_tools.py:340-393`）。
5. **`promconfig.py` SSH/本机写路径**（:747-808、:1926-2430、`LocalExecTransport` :2855-2912）→ 连带 `config.prom_target_*`（:284-323）、`node_exporter.manage` 能力、`web.py:5410-5420`。
6. **`write_reconcile.observe_host_write`**（:88-117）+ `write_observer` 的 host.exec 分支（:213）。
7. **`credentials.py`** `deploy_public_key`(:111) / `generate_and_store_keypair`(:99) + Web SSH 端点/凭据/公钥/连通测试 API（`web.py:4290-4744`、`:5039` `api_ssh_test`）。
8. **自动值班触主机**：`lite_worker` 的 `host.exec`（:26-29/:297-311）与 `incident.verify` 的 `checks.run_one`（:220-255）；`investigation.py` probe（:281）+ `capabilities.build_probe_plans`(:468)。
9. **MiMo 工具白名单**：`mimo_session.READONLY_TOOLS` 含 `ayana_host_exec`（:52-56）删除；`mimo_serve` `tool_allowlist`（:330-335）收紧；或直接停 `mcp_server.py`。
10. **消息入口残余**：`msgentry` 文法保留作审计；确认 `qqbot.py:225` / `wecom_bot` 无复活执行路径（PERM-15 已退役）。
11. **`shell.interactive` 能力**（`capabilities.py:303`）与全部 write 能力（:215-378）从 `list_capabilities` / Web 展示下线，防 UI 引导用户去找执行入口。
12. **`ram.py` + `ram.*` 工具 + `/api/settings/ram*`** —— 云写权限，与只观测冲突。
13. **`ayana-agent-runtime.service`** 从 `deploy/installation.py:35` `UNITS` 移除；`bootstrap.sh` 菜单去掉 lite/mimo 二选一（裁后两模式差异消失）。

### 6.3 建议的部署形态（裁后）

```
/opt/ayana/
├── app/       程序与运行依赖（单进程：ayana.service）
├── config/    config.json + secrets.json
├── data/      ayana.db + knowledge + 备份
└── backups/

config.json 关键项：
  agent_mode:            保留键但不再装配 Agent
  auto_investigate.enabled: false
  agent_tui_enabled:     false
  prometheus_config.ssh_asset_id: ""   ← 走本地目录
  observe_only:          true          ← 新增，4 个 choke point 读它
  prometheus_url / alertmanager_url / alertmanager_webhook_path
  node_watch.{send,recv} 可选
```

Web 上保留的页面：总览、资源监控、业务检查（若选 §4.1-B）、工单、审计、通知、知识、节点守望、设置（模型/监控接入/账号安全）。
下线的页面：连接（SSH 端点/凭据/账号组）、终端、Agent 会话/工作台、RAM 云账号、写结果核销。

### 6.4 可选增强（不改架构）

若希望「零 SSH」仍能保留自动调查价值：`investigation.py` 可改为纯 Prometheus + 知识库 + LLM 摘要（去掉 `:281` 的 probe 与 `build_probe_plans`），`lite_worker` 的 `LITE_TOOLS` 去掉 `host.exec` / `incident.verify` 后仍可跑告警摘要与工单备注。这属于增量，不阻塞主裁剪。

---

## 7. 测试影响清单

改造后必然挂掉的测试（按域分组，供改造者逐个更新/删除）：

**写路径核心**
`test_p4_1_write_ops.py` · `test_p4_2_write_path.py` · `test_incident_write_binding.py` · `test_write_observer.py` · `test_write_reconcile.py` · `test_execution_observation.py` · `test_irreversible_notice.py` · `test_incident_execution_view.py` + `test_incident_execution_ui.cjs` · `test_task_observation.py` · `test_loop_observation.py`

**执行契约 / 白名单**
`test_live_execution_contract.py` · `test_cmd_whitelist_unified.py` · `test_msgentry.py` · `test_retired_message_entry.py` · `test_speed_supreme_p0.py` · `test_speed_supreme_p1/p2/p3.py` · `test_resolve_exec_channel.py` · `test_mcp_check_contract.py` · `test_mcp_launcher.py`

**终端 / SSH**
`test_terminal.py` · `test_terminal_clipboard.cjs` · `test_v041_ssh.py` · `test_ssh_endpoint_preservation.py` · `test_ssh_group_migration.py`

**Agent / 会话**
`test_native_duty_safety.py` · `test_native_receipts.py` · `test_native_tui_proxy.py` · `test_native_tui_runtime.py` · `test_native_turn_admission.py` · `test_native_workbench_ui.cjs` · `test_agent_activity.py` · `test_agent_authority.py` · `test_agent_work_scope_roles.py` · `test_agent_async_boundaries.py` · `test_agent_state.py` · `test_session_lifecycle.py` · `test_p4_3_auto_investigate.py`

**lite 值班（含写）**
`test_lite_agent.py` · `test_lite_worker.py` · `test_lite_web.py` · `test_lite_model_ui.cjs`

**检查 / 部署契约**
`test_checks.py` · `test_check_recovery.py` · `test_promconfig.py` · `test_promconfig_write_errors.py` · `test_bootstrap_contract.py` · `test_installation_contract.py` · `test_unified_web_permissions.py` · `test_perm_model.py` · `test_policy.py` · `test_workspace_improvements.py` · `test_lifecycle_consistency.py`

**保留不动的测试（回归基线）**
`test_monitor.py` · `test_monitor_address.py` · `test_monitor_business.py` · `test_monitor_setup.py` · `test_monitor_ui.cjs` · `test_host_health.py` · `test_health.py` · `test_system_health_ratio.py` · `test_nodewatch.py` · `test_notify_channels.py` · `test_messagelog.py` · `test_knowledge.py` · `test_knowledge_storage.py` · `test_auth.py` · `test_auth_hardening.py` · `test_password_change_flow.py` · `test_setup_register.py` · `test_security.py` · `test_security_ui.cjs` · `test_settings_center_backend.py` · `test_settings_ui.cjs` · `test_global_settings.py` · `test_recovery_evidence.py`（需随 §4.3 调整契约）· `test_dashboards` 相关

---

## 8. 待决策问题（请在开工前拍板）

1. **「读取能力」的边界**——是「零 SSH」（Prometheus + Alertmanager 为唯一数据源），还是「保留 SSH 只读、只禁写」？
   本文档按**零 SSH** 撰写。若只要禁写，§2 域 F 里 `transport.probe`、`readonly_commands`、`checks.py`、`credentials.py` 可整体保留，裁剪量减少约 40%，但需另行加固（`exec_shell` 是绕过 token 元字符检查的口子，必须封）。

2. **原生业务检查三选一**（§4.1）：A 整体停用 / B 端口检查改本机 TCP / C 保留 SSH 只读。

3. **Prometheus 配置管理**：是否还需要在 Web 上改 scrape target / 规则？
   - 需要 → 保留本地目录模式（`ssh_asset_id=""`），删 SSH 模式与 node_exporter 管理。
   - 不需要 → `promconfig.py` 可整体下线，只留 `/api/prom/probe` 与只读 targets 视图。

4. **Agent 自动调查**（纯 Prom + LLM 摘要、不碰主机）是否保留？保留则 `auto_investigate.py` / `investigation.py` 需去掉 probe 分支；不保留则连 `llm.py` 与模型配置页也可下线。

5. **通知渠道**：QQ（`ws_host:6199`）与企业微信机器人是否保留？保留则 `msgentry.py` / `qqbot.py` / `wecom_*.py` 留，但要确认其中不复活执行命令入口（PERM-15 已退役，见 `qqbot.py:225`）。

6. **审计是否需要记录「被拒绝的执行尝试」**？需要则 §6.1 的 fail-closed 必须写 `audit_log`（推荐写，便于安全审计）。

---

## 附：坐标速查

| 想改什么 | 去哪 |
| --- | --- |
| 加全局只读开关 | 新键进 `config.py` DEFAULTS（:23）+ 4 个 choke point（§6.1） |
| 封 MCP 写 | `mcp_tools.py:1389` `_require_write_mode`、`:60` `OpsContext.readonly`、`:508` authority 消费点 |
| 封 SSH | `transport.py:675` `_run_command`、:947 `resolve_exec_channel` |
| 封 Web 终端 | `terminal.py:240` + `web.py:4902` + `main.py:341` |
| 封原生检查 | `checks.py:550` `run_one` + `main.py:417` |
| 下线 Agent 服务 | `deploy/installation.py:35` `UNITS`、`agent_runtime.py` |
| 关自动调查 | `config.auto_investigate.enabled=false` |
| 关 TUI/serve | `agent_tui_enabled=false` + `mimo_serve_external=true` |
| promconfig 不走 SSH | `prometheus_config.ssh_asset_id=""` |
| 看能力目录 | `capabilities.py:59` `CAPABILITIES`（read 14 / write 11，共 25） |
| 看角色 | `access.py:45-58`（admin / viewer） |
| 看审计写入 | `db.py:1626` `Database.audit()` |
| 看全部路由 | `web.py:188-423` |
