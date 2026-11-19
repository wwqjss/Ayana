"""Ayana MCP 工具集（薄层）。

工具命名对齐 HANDOFF：host.exec / metrics.query / incident.* / knowledge.*。
复用现有服务、SSH 凭据、审批与审计；受管调用逐次核对会话实际权限。
"""

from __future__ import annotations

import json
import shlex
from copy import copy
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from .ntsafe import NTResult
from .transport import TransportError, session_dispatch_guard, session_ssh_scope


class McpToolError(Exception):
    def __init__(self, code: str, message: str = "", detail: dict | None = None, *,
                 dispatch_not_started: bool = False):
        self.code = code
        self.message = message or code
        self.detail = detail if isinstance(detail,dict) else {}
        self.dispatch_not_started = dispatch_not_started
        if dispatch_not_started:
            self.detail = {**self.detail, "executed": False, "dispatch_not_started": True}
        super().__init__(self.message)


def _clip(text: str, limit: int = 8000) -> str:
    t = text or ""
    return t if len(t) <= limit else t[:limit] + "\n…[truncated]"


def _result_payload(res: NTResult) -> dict[str, Any]:
    return {
        "ok": res.ok,
        "output": res.clipped(8000),
        "returncode": res.returncode,
        "timed_out": res.timed_out,
        "mode": res.mode,
        "account": res.account,
        "account_group": getattr(res, "account_group", ""),
    }


@dataclass
class OpsContext:
    """MCP 工具运行所需的最小服务面。"""

    transport: Any
    prom: Any
    incidents: Any
    knowledge: Any
    db: Any = None
    notifier: Any = None
    session_bridge: Any = None
    # P4.3：只读模式（自动调查用）——执行层拒写，不靠提示词
    readonly: bool = False
    # 最终架构：自治写 / 配置 / 闭环 / 软约束
    actions: Any = None
    promconfig: Any = None
    ops_loop: Any = None
    constraints: Any = None
    checks: Any = None
    ram: Any = None
    managed_context: bool = False


TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "host.exec",
        "description": (
            "在资产上执行通用 shell 命令（调查与变更统一入口）。"
            "权限=目标机 SSH 账户。所有用途使用会话选定账号组，未指定时继承全局默认。"
            "channel=write(默认)|read 仅标注用途，不切换账号组。"
            "云主机防火墙、安全组或端口放行查询，先用 ram.capabilities 核对云侧入口，存在对应云接入时优先通过 ram.query 查询云侧规则。"
            "明确指定 ufw/iptables 等主机防火墙时使用本工具。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "asset_id": {"type": "string", "description": "资产 ID"},
                "command": {"type": "string", "description": "远端 shell 命令行"},
                "incident_id": {"type": "string", "description": "本次写操作所属未关闭工单；多个未关闭关联时必须指定，唯一时自动绑定。手动会话仅有关联的已关闭历史工单时，省略此字段可执行独立任务"},
                "timeout_sec": {"type": "number", "description": "超时秒，默认 12"},
                "channel": {
                    "type": "string",
                    "enum": ["write", "read"],
                    "description": "变更或调查用途，默认 write；使用相同的会话账号组",
                },
            },
            "required": ["asset_id", "command"],
        },
    },
    {
        "name": "metrics.query",
        "description": "查询已接入的 Prometheus（PromQL 即时查询，返回样本列表）。不读取 Ayana 原生检查；未接入 Prometheus 时请用 config.check_list 查看原生结果，无需为此安装 Prometheus。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "PromQL 表达式"},
                "timeout_sec": {"type": "number", "description": "超时秒，默认 8"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "incident.list",
        "description": "列出事件（默认全部，可按 status 过滤 open/closed）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "description": "open|closed，空=全部"},
                "limit": {"type": "integer", "description": "条数，默认 20"},
            },
        },
    },
    {
        "name": "incident.get",
        "description": "事件摘要 + 时间线证据 + 关联动作/调查。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "incident_id": {"type": "string"},
            },
            "required": ["incident_id"],
        },
    },
    {
        "name": "incident.note",
        "description": "向事件时间线追加调查笔记（结论、证据、下一步）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "incident_id": {"type": "string"},
                "text": {"type": "string", "description": "笔记正文"},
            },
            "required": ["incident_id", "text"],
        },
    },
    {
        "name": "incident.close",
        "description": "结案。reason 必填；已验证恢复才写 verified，否则如实记录。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "incident_id": {"type": "string"},
                "reason": {"type": "string", "description": "结案原因/恢复说明"},
            },
            "required": ["incident_id", "reason"],
        },
    },
    {
        "name": "knowledge.query",
        "description": "检索知识库（Markdown）。可按资产/对象/关键词/标签过滤。仅 active 可作调查依据。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "asset_id": {"type": "string"},
                "object": {"type": "string", "description": "对象名，如 mysql"},
                "query": {"type": "string", "description": "词面关键词"},
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "标签列表（任一命中）",
                },
                "status": {"type": "string", "description": "默认 active；可查历史"},
                "limit": {"type": "integer", "description": "条数，默认 10"},
            },
        },
    },
    {
        "name": "knowledge.get",
        "description": "按 doc_id 取知识全文（front matter + 正文）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "doc_id": {"type": "string"},
            },
            "required": ["doc_id"],
        },
    },
    {
        "name": "knowledge.upsert",
        "description": (
            "写入/更新知识（自动积累）。恢复已验证 → verified=result 且 status=active；"
            "纯推测 → verified=speculation（不进自动上下文）。"
            "相似条目自动合并并 revision+1，不重复建文档。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "type": {
                    "type": "string",
                    "enum": ["system", "issue", "procedure", "note"],
                },
                "objects": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "如 [kanata:mysql]",
                },
                "tags": {"type": "array", "items": {"type": "string"}},
                "body": {"type": "string", "description": "Markdown 正文"},
                "verified": {
                    "type": "string",
                    "enum": ["result", "speculation", "none"],
                    "description": "result=恢复已验证；speculation=纯推测",
                },
                "root_cause": {"type": "string", "description": "可 unknown"},
                "source_incident": {"type": "string"},
                "verified_at": {"type": "string", "description": "ISO8601"},
                "doc_id": {"type": "string", "description": "指定更新已有文档"},
                "change_note": {"type": "string", "description": "本次变更说明"},
            },
            "required": ["title", "objects"],
        },
    },
    {
        "name": "asset.list",
        "description": "列出资产（id/名称/Prometheus 标签/启用状态）。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "session.get",
        "description": "取 Incident 的调查 Session（映射/prompt）。无则自动创建（同 Incident 复用）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "incident_id": {"type": "string"},
            },
            "required": ["incident_id"],
        },
    },
    {
        "name": "session.write_ops",
        "description": "查该 Incident 的写操作台账（防重复执行）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "incident_id": {"type": "string"},
            },
            "required": ["incident_id"],
        },
    },
    {
        "name": "session.claim",
        "description": "在当前真实原生会话中申请参与工单。若同一工单或目标已有任务，停止重复处置并返回已有会话；不会替换自动值班主会话。",
        "inputSchema": {"type":"object","properties":{"incident_id":{"type":"string"}},"required":["incident_id"]},
    },
    {
        "name": "session.remote",
        "description": (
            "受管原生模式将工单关联到当前真实会话，返回已有RID，不另起任务；新任务输入使用当前CLI。"
            "兼容独立旧客户端的远端会话创建接口。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "incident_id": {"type": "string"},
                "prompt": {"type": "string", "description": "首轮调查 prompt；空则用自动生成"},
                "force_new": {"type": "boolean", "description": "强制新建远端会话"},
            },
            "required": ["incident_id"],
        },
    },
    {
        "name": "ops.constraints",
        "description": "读取当前生效的 MiMoCode 运维软约束文本（无进展/同方案失败/转人工）。",
        "inputSchema": {"type": "object", "properties": {"category": {"type":"string","enum":["core","execution","cloud","checks","panels"]}, "if_version": {"type":"string","maxLength":64}}, "additionalProperties": False},
    },
    {
        "name": "ops.loop_status",
        "description": "读取当前工单状态和已退役调度器的历史快照；旧停止原因不代表当前会话控制状态，恢复须另看真实验证证据。",
        "inputSchema": {
            "type": "object",
            "properties": {"incident_id": {"type": "string"}},
            "required": ["incident_id"],
        },
    },
    {
        "name": "config.prom_target_add",
        "description": (
            "向 Prometheus 增加监控（校验+备份+回滚）。普通采集使用 address=host:port；"
            "HTTP 健康探测使用 address=http(s)://... 并指定 probe.exporter=blackbox:9115，"
            "可选 probe.module（默认 http_2xx）和 probe.job_name。无需手写 relabel 配置。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "address": {"type": "string"},
                "labels": {"type": "object"},
                "probe": {
                    "type": "object",
                    "properties": {
                        "exporter": {"type": "string", "description": "Blackbox Exporter host:port"},
                        "module": {"type": "string", "default": "http_2xx"},
                        "job_name": {"type": "string", "description": "独立任务名；省略时按探测参数生成"},
                    },
                    "required": ["exporter"],
                    "additionalProperties": False,
                },
            },
            "required": ["address"],
        },
    },
    {
        "name": "config.prom_target_update",
        "description": "更新 Prometheus 采集目标。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "address": {"type": "string"},
                "new_address": {"type": "string"},
                "labels": {"type": "object"},
            },
            "required": ["address"],
        },
    },
    {
        "name": "config.prom_target_delete",
        "description": "删除 Prometheus 采集目标。",
        "inputSchema": {
            "type": "object",
            "properties": {"address": {"type": "string"}},
            "required": ["address"],
        },
    },
    {
        "name": "config.check_list",
        "description": "列出现有 SSH 业务检查。可按 asset_id 过滤。",
        "inputSchema": {
            "type": "object",
            "properties": {"asset_id": {"type": "string"}},
        },
    },
    {
        "name": "config.check_add",
        "description": (
            "新增 Ayana 原生 SSH 业务检查（不依赖 Prometheus，service|port|command）。"
            "校验规则与 Web 表单一致：kind=service 需 params.unit；"
            "kind=port 使用 params.protocol/port，例如 {protocol:'tcp',port:443}；"
            "kind=command 使用 params.argv 字符串数组，例如 {argv:['curl','-q','-fsS','https://example.com/health']}，expect 省略或 {exit_code:0}。"
            "命令仅允许 curl/wget/ps/ss/echo/true/false/nc/ping；curl 必须以 -q 开头，禁止 shell 管道、脚本和任意文件读写。"
            "参数拒绝表示未创建检查，按 issues 和返回的参数契约修正，不要仅更换 name 重复试探。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "asset_id": {"type": "string"},
                "kind": {"type": "string", "enum": ["service", "port", "command"]},
                "name": {"type": "string", "maxLength": 64, "description": "显示名称；省略时自动生成"},
                "params": {"type": "object", "properties": {
                    "unit": {"type": "string", "maxLength": 64, "description": "service 检查的 systemd unit，例如 nginx.service"},
                    "port": {"type": "integer", "minimum": 1, "maximum": 65535},
                    "protocol": {"type": "string", "enum": ["tcp", "udp"], "default": "tcp"},
                    "argv": {"type": "array", "minItems": 1, "maxItems": 8,
                             "items": {"type": "string", "minLength": 1, "maxLength": 120},
                             "description": "command 检查的分词数组，例如 ['curl','-q','-fsS','https://example.com/health']；不是 cmd 字符串"},
                }, "additionalProperties": False},
                "expect": {"type": "object", "properties": {
                    "active_state": {"type": "string", "enum": ["active"]},
                    "exit_code": {"type": "integer", "enum": [0]},
                }, "additionalProperties": False, "description": "可省略；service 默认 active，command 默认 exit_code=0，port 使用空对象"},
                "interval_sec": {"type": "integer", "minimum": 15, "maximum": 3600},
                "fail_threshold": {"type": "integer", "minimum": 1, "maximum": 10},
                "severity": {"type": "string", "enum": ["info", "warning", "critical"]},
            },
            "required": ["asset_id", "kind", "params"],
        },
    },
    {
        "name": "config.check_update",
        "description": "更新现有检查。可改 name/params/expect/interval_sec/fail_threshold/severity/enabled。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "name": {"type": "string"},
                "params": {"type": "object"},
                "expect": {"type": "object"},
                "interval_sec": {"type": "integer"},
                "fail_threshold": {"type": "integer"},
                "severity": {"type": "string"},
                "enabled": {"type": "boolean"},
            },
            "required": ["id"],
        },
    },
    {
        "name": "config.check_delete",
        "description": "删除检查。",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
        },
    },
    {
        "name": "ram.capabilities",
        "description": (
            "查看 RAM 云管能力面：操作者权限表（RAM 策略源码）解析出的动作清单。"
            "返回接入账户、绑定资产、地域及有效动作，云主机防火墙或安全组查询先据此选择目标账户与云产品。"
            "只在清单内行动；清单外的动作不要尝试。"
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "ram.query",
        "description": (
            "调用阿里云 OpenAPI（诊断入口）。product=swas-open/ecs/vpc/rds/cms/ram 等，action 如 ListInstances。"
            "权限=目标接入的权限表∩云端 RAM 策略；无权限直接返回 denied，不重试、不改参绕过。"
            "必须用 connection 明确指定目标账户（同一资产可绑定多个账户，不做隐式挑选）。"
            "云防火墙查询先匹配资产与地域、实例。轻量应用服务器用 swas-open 的 ListRegions/ListInstances 发现目标，"
            "再用 ListFirewallRules 查询，params 传 RegionId 和 InstanceId。ECS 按能力清单查询实例及安全组。"
            "本工具严格只读：仅允许 List/Describe/Get/Query/Head 类动作；变更类动作请用 ram.exec 走受控写流程。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "product": {"type": "string", "description": "产品码，如 swas-open"},
                "action": {"type": "string", "description": "API 动作名，如 ListInstances"},
                "params": {"type": "object", "description": "业务参数"},
                "version": {"type": "string", "description": "API 版本，缺省按产品推断"},
                "connection": {"type": "string", "description": "目标接入账户名称或 ID（必填）"},
            },
            "required": ["product", "action", "connection"],
        },
    },
    {
        "name": "ram.exec",
        "description": (
            "调用阿里云 OpenAPI 的变更类动作（写）。动作须在目标接入的权限表内且云端 RAM 策略放行；"
            "经写台账 claim→执行→核销留痕，失败不盲目重试。必须用 connection 明确指定目标账户。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "product": {"type": "string", "description": "产品码，如 swas-open"},
                "action": {"type": "string", "description": "API 动作名，如 RebootInstance"},
                "params": {"type": "object", "description": "业务参数"},
                "version": {"type": "string", "description": "API 版本，缺省按产品推断"},
                "connection": {"type": "string", "description": "目标接入账户名称或 ID（必填）"},
            },
            "required": ["product", "action", "connection"],
        },
    },
]


_MANAGED_MUTATIONS = frozenset({
    "incident.note", "incident.close", "knowledge.upsert", "session.remote",
    "config.prom_target_add", "config.prom_target_update", "config.prom_target_delete",
    "config.check_add", "config.check_update", "config.check_delete",
    "ram.exec",
})

_RAM_RESOURCE_ID_KEYS = (
    "InstanceId", "SecurityGroupId", "DiskId", "SnapshotId", "VolumeId",
    "LoadBalancerId", "DBInstanceId", "BucketName",
)


def _ram_resource_target(args: dict[str, Any]) -> str:
    """云写目标资源标识：账户+产品+地域+资源 ID。

    供写台账 unknown 保护按资源拦截——同一资源结果未确认前不得继续变更。
    """
    connection = str(args.get("connection") or "").strip()
    product = str(args.get("product") or "").strip()
    params = args.get("params") if isinstance(args.get("params"), dict) else {}
    region = str(params.get("RegionId") or "").strip()
    parts = [connection, product, region]
    for key in _RAM_RESOURCE_ID_KEYS:
        val = params.get(key)
        if val is not None and str(val).strip():
            parts.append(f"{key}={val}")
    return "ram:" + ":".join(p for p in parts if p)


# One registry drives runtime admission, discovery, and dispatch contracts.
from .tool_catalog import SEARCH_SPEC, CALL_SPEC, DASHBOARD_SPECS
from .task_reports import REPORT_SPEC
TOOL_SPECS.extend([SEARCH_SPEC, CALL_SPEC, REPORT_SPEC, *DASHBOARD_SPECS])


class OpsTools:
    """把 HANDOFF §4 工具映射到 Ayana 服务。"""

    def __init__(self, ctx: OpsContext):
        self.ctx = ctx

    def specs(self, *, compact: bool = False) -> list[dict[str, Any]]:
        specs = [dict(s) for s in TOOL_SPECS]
        core = {"tools.search","tools.call","ops.constraints","task.report","host.exec","incident.get"}
        return [s for s in specs if s["name"] in core] if compact else specs

    def _with_authority(self, session_id: str, *, approved: bool = False) -> "OpsTools":
        from .agent_authority import AuthorityError, resolve_authority

        try:
            authority = resolve_authority(self.ctx.db, session_id)
        except AuthorityError as exc:
            raise McpToolError(exc.code, str(exc)) from exc
        scoped = copy(self.ctx)
        scoped.readonly = self.ctx.readonly or authority["access_mode"] == "readonly"
        scoped.authority_session_id = session_id
        scoped.authority_approval_mode = authority["approval_mode"]
        scoped.authority_revision = authority.get("revision")
        scoped.effective_permissions = authority
        scoped.approved_write = approved
        scoped.mcp_incident_scope = f"_session:{session_id}"
        return OpsTools(scoped)

    async def call(
        self, name: str, arguments: dict[str, Any] | None = None, *,
        invocation_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self.ctx.managed_context:
            from .agent_authority import AuthorityError, resolve_remote_authority

            if not isinstance(invocation_context, dict) or not all(
                isinstance(invocation_context.get(key), str) and invocation_context[key].strip()
                for key in ("sessionId", "turnId", "actorId")
            ):
                raise McpToolError("trusted_session_context_required")
            try:
                authority = resolve_remote_authority(self.ctx.db, invocation_context["sessionId"])
            except AuthorityError as exc:
                raise McpToolError(exc.code, str(exc)) from exc
            scoped = self._with_authority(authority["session_id"])
            scoped.ctx.report_task_key = "turn:"+invocation_context["turnId"]
            from .task_reports import TaskReports
            reports = TaskReports(self.ctx.db)
            reports.bind_turn(authority["session_id"], scoped.ctx.report_task_key)
            with session_ssh_scope(self.ctx.db,authority["session_id"]):
                result = await scoped._call(name, arguments)
            reports.bind_turn(authority["session_id"], scoped.ctx.report_task_key)
            return result
        return await self._call(name, arguments)

    async def call_approved(
        self, name: str, arguments: dict[str, Any], *, authority_session_id: str,
    ) -> dict[str, Any]:
        """Internal Web approval dispatch; never derived from model arguments."""
        if name not in _MANAGED_MUTATIONS:
            raise McpToolError("invalid_pending_tool", name)
        scoped = self._with_authority(authority_session_id, approved=True)
        with session_ssh_scope(self.ctx.db,authority_session_id):
            return await scoped._call(name, arguments)

    async def call_for_session(
        self, name: str, arguments: dict[str, Any], *, authority_session_id: str,
        report_task_key: str = "", report_incident_id: str = "", report_generation: int | None = None,
    ) -> dict[str, Any]:
        """Trusted in-process worker entry; never registered as an MCP tool.

        The worker supplies its persistent session binding, independently of
        model arguments. All existing account-group, dispatch and ledger
        checks still run in the shared handlers.
        """
        session = self.ctx.db.query_one(
            "SELECT status FROM duty_sessions WHERE id=?", (authority_session_id,))
        if not session or session["status"] != "open":
            raise McpToolError("session_not_open", dispatch_not_started=True)
        scoped = self._with_authority(authority_session_id)
        scoped.ctx.report_task_key = report_task_key
        scoped.ctx.report_incident_id = report_incident_id
        scoped.ctx.report_generation = report_generation
        with session_dispatch_guard(self.ctx.db, authority_session_id):
            return await scoped._call(name, arguments)

    def _validate_incident_scope(self, args: dict[str, Any]) -> None:
        sid = getattr(self.ctx, "authority_session_id", "")
        incident_id = args.get("incident_id") or args.get("source_incident")
        if sid and incident_id:
            from .agent_work_scope import find_work_conflict
            conflict = find_work_conflict(self.ctx.db,sid,incident_id=str(incident_id))
            if conflict:
                raise McpToolError("work_already_running",conflict["message"],conflict)
            row = self.ctx.db.query_one(
                "SELECT 1 FROM session_incidents WHERE session_id=? AND incident_id=?",
                (sid, str(incident_id)),
            )
            if not row:
                owner = self._bridge().get_mapping(str(incident_id)) or {}
                raise McpToolError("incident_session_mismatch",
                    "当前会话尚未关联该工单；先调用 ayana_session_claim 申请参与，已有任务时进入原会话。",
                    {"current_session_id":sid,"owner_session_id":owner.get("session_id") or "",
                     "incident_id":str(incident_id),"next_tool":"ayana_session_claim","stop_processing":True})

    async def _call(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = arguments or {}
        if name == "action.execute":
            raise McpToolError("tool_retired", "action.execute is retired; use host.exec for session execution.")
        handlers: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]] = {
            "tools.search": self.tools_search,
            "tools.call": self.tools_call,
            "task.report": self.task_report,
            "dashboard.list": self.dashboard_list,
            "dashboard.upsert": self.dashboard_upsert,
            "dashboard.remove": self.dashboard_remove,
            "dashboard.preview": self.dashboard_preview,
            "host.exec": self.host_exec,
            "metrics.query": self.metrics_query,
            "ram.capabilities": self.ram_capabilities,
            "ram.query": self.ram_query,
            "ram.exec": self.ram_exec,
            "incident.list": self.incident_list,
            "incident.get": self.incident_get,
            "incident.note": self.incident_note,
            "incident.close": self.incident_close,
            "knowledge.query": self.knowledge_query,
            "knowledge.get": self.knowledge_get,
            "knowledge.upsert": self.knowledge_upsert,
            "asset.list": self.asset_list,
            "session.get": self.session_get,
            "session.write_ops": self.session_write_ops,
            "session.remote": self.session_remote,
            "session.claim": self.session_claim,
            "ops.constraints": self.ops_constraints,
            "ops.loop_status": self.ops_loop_status,
            "config.prom_target_add": self.config_prom_target_add,
            "config.prom_target_update": self.config_prom_target_update,
            "config.prom_target_delete": self.config_prom_target_delete,
            "config.check_list": self.config_check_list,
            "config.check_add": self.config_check_add,
            "config.check_update": self.config_check_update,
            "config.check_delete": self.config_check_delete,
        }
        fn = handlers.get(name)
        if not fn:
            raise McpToolError("unknown_tool", name)
        try:
            if name == "session.remote" and getattr(self.ctx,"authority_session_id",""):
                return await fn(args)
            if name in _MANAGED_MUTATIONS and getattr(self.ctx, "authority_session_id", ""):
                self._require_write_mode(name)
                self._validate_incident_scope(args)
                return await self._managed_mutation(name, args, fn)
            return await fn(args)
        except McpToolError:
            raise
        except TransportError as e:
            raise McpToolError(e.code, str(e),getattr(e,"detail",{})) from e
        except Exception as e:  # noqa: BLE001 — 工具边界统一成结构化错误
            raise McpToolError("internal", f"{type(e).__name__}: {e}") from e

    async def tools_search(self, args):
        from .tool_catalog import search
        return search(self.specs(),args)

    async def tools_call(self, args):
        from .lite_agent import _schema_valid
        name = args.get("name")
        if not isinstance(name,str) or name.startswith("tools."):
            raise McpToolError("invalid_tool_name",dispatch_not_started=True)
        name = name.removeprefix("ayana_") if name.startswith("ayana_") else name
        spec = next((s for s in self.specs() if s["name"]==name or s["name"].replace(".","_")==name),None)
        if not spec or spec["name"].startswith("tools.") or not _schema_valid(args.get("arguments"),spec["inputSchema"]):
            raise McpToolError("invalid_tool_arguments","请先查找工具并按参数定义调用。",dispatch_not_started=True)
        return await self._call(spec["name"],args["arguments"])

    async def task_report(self, args):
        from .task_reports import TaskReports, ReportError
        try:
            return TaskReports(self.ctx.db).submit(getattr(self.ctx,"authority_session_id",""),getattr(self.ctx,"report_task_key",""),args,
                incident_id=getattr(self.ctx,"report_incident_id",""),generation=getattr(self.ctx,"report_generation",None))
        except ReportError as error:
            raise McpToolError("invalid_report",str(error),dispatch_not_started=True) from error

    def _dashboards(self):
        from .dashboards import Dashboards
        return Dashboards(self.ctx.db,self.ctx.prom)

    async def dashboard_list(self,args):
        from .dashboards import METRICS
        return {"ok":True,"panels":self._dashboards().list(args.get("asset_id","")),"metrics":METRICS}

    async def dashboard_upsert(self,args):
        self._require_write_mode("dashboard.upsert")
        from .dashboards import PanelError
        try:
            with session_dispatch_guard(self.ctx.db,getattr(self.ctx,"authority_session_id","")):
                return self._dashboards().upsert(args,actor=getattr(self.ctx,"authority_session_id","") or "mcp")
        except PanelError as error: raise McpToolError("invalid_panel",str(error),dispatch_not_started=True) from error

    async def dashboard_remove(self,args):
        self._require_write_mode("dashboard.remove")
        from .dashboards import PanelError
        try:
            with session_dispatch_guard(self.ctx.db,getattr(self.ctx,"authority_session_id","")):
                return self._dashboards().remove(args.get("id"),revision=args.get("revision"),actor=getattr(self.ctx,"authority_session_id","") or "mcp")
        except PanelError as error: raise McpToolError("invalid_panel",str(error),dispatch_not_started=True) from error

    async def dashboard_preview(self,args):
        from .dashboards import PanelError
        from .monitor import HostMonitor
        asset = self.ctx.db.query_one("SELECT prom_asset FROM assets WHERE id=?",(args.get("asset_id"),))
        if not asset: raise McpToolError("asset_not_found",dispatch_not_started=True)
        panel=args.get("panel",{})
        history = await HostMonitor(self.ctx.prom).host_history(asset["prom_asset"] or args["asset_id"],args.get("range","1h")) if panel.get("source")=="metric" else {}
        try: return await self._dashboards().evaluate(panel,asset_id=args["asset_id"],history=history,range_key=args.get("range","1h"))
        except PanelError as error: raise McpToolError("invalid_panel",str(error),dispatch_not_started=True) from error

    async def _managed_mutation(self, name: str, args: dict[str, Any], fn: Any) -> dict[str, Any]:
        self._require_write_mode(name)
        sid = self.ctx.authority_session_id
        br = self._bridge()
        incident_id = self.ctx.mcp_incident_scope
        action_key = br.make_action_key(sid, name, args, context="mcp-tool-write")
        payload = {"_ayana_session_id": sid, "_ayana_tool": name, "_ayana_arguments": args}
        # 逐动作审批已删除：直接 claim → 执行 → 审计/unknown
        operation = {"tool": name}
        if name.startswith("config.prom_target_"):
            operation["arguments"] = args
        target = ""
        if name == "ram.exec":
            target = _ram_resource_target(args)
            operation["arguments"] = args
            operation["resource_target"] = target
        claim = br.claim_write(incident_id, action_key, target=target, params=payload,
                               claimed_by="mcp_agent", authority_session_id=sid, operation=operation)
        if not claim.get("claimed"):
            return {"ok": False, "error": "idempotent_block", "detail": claim, "action_key": action_key}
        try:
            with session_dispatch_guard(self.ctx.db, sid, require_automatic=False,
                    asset_id=str(args.get("asset_id") or ""),object_id=str(args.get("object_id") or ""),
                    incident_id=str(args.get("incident_id") or args.get("source_incident") or "")):
                out = await fn(args)
        except Exception as exc:
            detail = getattr(exc, "detail", {})
            facts = detail.get("execution_facts", {}) if isinstance(detail, dict) else {}
            if facts.get("transaction_rolled_back") is True:
                br.complete_write(incident_id, action_key, ok=False,
                                  result=json.dumps({"error": getattr(exc, "code", "failed"), "execution_facts": facts}),
                                  observed_result=True)
                br.set_write_observation(incident_id, action_key, reconciliation={"status": "resolved",
                    "message": "变更未通过检查，系统已恢复原配置；本次变更没有生效。", "evidence": facts})
            elif getattr(exc, "dispatch_not_started", False):
                br.release_write(incident_id, action_key, confirmed_safe=True, reason=getattr(exc, "code", "failed"))
            else:
                code = str(getattr(exc, "code", "") or type(exc).__name__)
                reason = code + (": " + str(exc)[:300] if str(exc) and str(exc) != code else "")
                br.mark_unknown(incident_id, action_key, reason=reason)
            raise
        br.complete_write(incident_id, action_key, ok=out.get("ok", True), result=json.dumps(out, default=str),
                          observed_result=True)
        self._audit_write("", name, "success" if out.get("ok", True) else "failed", sid)
        return out

    # ---- ram（云管：能力随授权伸缩，清单外不撞不重试）----

    def _ram(self):
        ram = getattr(self.ctx, "ram", None)
        if ram is None:
            raise McpToolError("not_configured", "RAM 接入未装配")
        return ram

    def _ram_call(self, args: dict[str, Any], *, force_readonly: bool = False) -> dict[str, Any]:
        from .ram import RamError, is_read_action

        self._require_session_active()
        product = str(args.get("product") or "").strip()
        action = str(args.get("action") or "").strip()
        connection = str(args.get("connection") or "").strip()
        if not product or not action:
            raise McpToolError("bad_request", "product 与 action 必填")
        if not connection:
            raise McpToolError("connection_required", "云操作必须明确目标接入账户（connection）")
        params = args.get("params") or {}
        if not isinstance(params, dict):
            raise McpToolError("bad_request", "params 必须是对象")
        if force_readonly and not is_read_action(action):
            raise McpToolError(
                "ram_query_rejects_write",
                f"ram.query 仅允许只读动作（List/Describe/Get/Query/Head）；{action} 会改变云资源，"
                "请改用 ram.exec 走受控写流程（含会话状态检查与写台账）。",
                {"action": f"{product}:{action}", "next_step": "use_ram_exec"},
            )
        try:
            return self._ram().call(
                product, action, params,
                version=str(args.get("version") or ""),
                readonly_ctx=force_readonly or bool(getattr(self.ctx, "readonly", False)),
                connection=connection,
            )
        except RamError as e:
            # 请求发出前的本地校验失败（连接名、能力清单、保留字段等）不是
            # "结果未知"，不得占用 unknown 保护；标记 dispatch_not_started 以正常收敛。
            pre_dispatch = e.code in (
                "connection_required", "connection_not_found", "not_configured",
                "reserved_param", "not_in_capabilities", "readonly_rejects_write",
                "unknown_product", "region_required", "bad_region",
            )
            raise McpToolError(e.code, e.message, e.detail,
                               dispatch_not_started=pre_dispatch) from e

    async def ram_capabilities(self, args: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, **self._ram().capabilities()}

    async def ram_query(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._ram_call(args, force_readonly=True)

    async def ram_exec(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._ram_call(args)

    # ---- host ----

    async def host_exec(self, args: dict[str, Any]) -> dict[str, Any]:
        from .msgentry import classify_shell_command

        self._require_session_active()
        asset_id = str(args.get("asset_id") or "").strip()
        command = args.get("command")
        if not asset_id:
            raise McpToolError("bad_request", "asset_id required")
        if not isinstance(command, str) or not command.strip():
            raise McpToolError("bad_request", "command required")
        channel = str(args.get("channel") or "write")
        if channel not in ("write", "read"):
            raise McpToolError("bad_request", "channel must be write|read")
        timeout = args.get("timeout_sec")
        try:
            timeout_f = float(timeout) if timeout is not None else None
        except (TypeError, ValueError) as e:
            raise McpToolError("bad_request", "timeout_sec must be a number") from e

        cls = classify_shell_command(command)
        # 自动调查复用严格的只读参数语法；首命令分类不足以约束复合 shell。
        if getattr(self.ctx, "readonly", False):
            from .readonly_commands import readonly_command

            try:
                tokens = shlex.split(command)
            except ValueError:
                tokens = []
            if cls != "read" or not readonly_command(tokens):
                self._audit_write(asset_id, command, "rejected_readonly", cls)
                raise McpToolError(
                    "readonly_mode_rejects_write",
                    f"当前会话为只读，命令未通过既有只读语法校验；classified={cls}",
                    {"effective_permissions":getattr(self.ctx,"effective_permissions",{}),"classified":cls},
                )
            # 重新引用参数，避免让原始 shell 字符串引入额外解释。
            command = shlex.join(tokens)
        # read 通道不得跑写/未知命令，防 shell 包装绕过
        if channel == "read" and cls != "read":
            raise McpToolError(
                "write_not_allowed_on_read_channel",
                f"classified={cls}; 命令未被识别为受支持的只读语法，本次没有执行。"
                "普通会话可用 channel=write 将此诊断记入受控执行台账，仍使用同一账号组；只读会话不能这样重试。",
                {"classified": cls, "executed": False,
                 "next_step": "use_channel_write_with_ledger", "same_account_group": True},
            )
        # 只读模式：只要分类是 read 就走读通道，不进写台账
        if getattr(self.ctx, "readonly", False):
            res = await self.ctx.transport.exec_shell(
                asset_id, command, timeout_f, channel="read"
            )
            return {**_result_payload(res), "classified": cls, "readonly": True}
        # write 通道或未知类别的写 → 受控执行（台账+审计+unknown 语义）
        if channel == "write" or cls != "read":
            return await self._controlled_write(
                asset_id=asset_id,
                command=command,
                timeout=timeout_f,
                channel=channel,
                classified=cls,
                requested_incident=args.get("incident_id"),
            )
        res = await self.ctx.transport.exec_shell(
            asset_id, command, timeout_f, channel="read"
        )
        return {**_result_payload(res), "classified": "read"}

    async def _controlled_write(
        self,
        *,
        asset_id: str,
        command: str,
        timeout: float | None,
        channel: str,
        classified: str,
        requested_incident: str | None = None,
    ) -> dict[str, Any]:
        """统一受控写：claim → 执行 → 结果/unknown → 审计（无逐动作审批）。"""
        from .exec_facts import announce_irreversible, classify_exec_result, looks_irreversible
        from .agent_work_scope import WorkScopeError, claim_target, resolve_incident_write_scope

        self._require_write_mode("host.exec")
        authority_sid = getattr(self.ctx, "authority_session_id", "")
        if requested_incident is not None and (not isinstance(requested_incident, str) or not requested_incident.strip()):
            raise McpToolError("bad_request", "incident_id must be a non-empty string")
        scope = {"incident_id": "", "generation": 0, "scope": "session"}
        if authority_sid:
            try:
                scope = resolve_incident_write_scope(self.ctx.db, authority_sid, asset_id,
                                                     incident_id=(requested_incident or "").strip())
                claim_target(self.ctx.db, authority_sid, asset_id=asset_id, object_id="*",
                             incident_id=scope["incident_id"])
            except WorkScopeError as exc:
                raise McpToolError(exc.code, str(exc), exc.detail) from exc
        elif requested_incident:
            raise McpToolError("trusted_session_context_required")

        br = getattr(self.ctx, "session_bridge", None)
        incident_id = scope["incident_id"] or str(getattr(self.ctx, "mcp_incident_scope", "") or "_mcp_")
        action_key = ""
        if br is not None:
            try:
                action_key = br.make_action_key(
                    asset_id,
                    "exec_shell",
                    {"command": command, "channel": channel, "classified": classified},
                    context=(f"mcp-host-exec:generation:{scope['generation']}" if scope["generation"] else "mcp-host-exec"),
                )
                claim = br.claim_write(
                    incident_id,
                    action_key,
                    target=asset_id,
                    params={"command": command, "channel": channel,
                            **({"_ayana_session_id": authority_sid} if authority_sid else {})},
                    claimed_by="mcp_agent",
                    incident_generation=scope["generation"],
                    **({"authority_session_id": authority_sid} if authority_sid else {}),
                )
            except WorkScopeError as e:
                raise McpToolError(e.code, str(e), e.detail) from e
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "error": "claim_failed", "message": str(e)}
            if not claim.get("claimed"):
                return {
                    "ok": False,
                    "error": "idempotent_block",
                    "executed": False,
                    **({"already_done": True, "exec_state": "already_done", "previous_result": claim.get("result", ""),
                        "message": "该操作已有成功完成记录，本次没有重复执行。"} if claim.get("already_done") else {}),
                    "detail": claim,
                    "action_key": action_key,
                    **scope,
                    "idempotent_incident": incident_id,
                }
            self._audit_write(asset_id, command, "claimed", "", channel=channel,
                              incident_id=scope["incident_id"], generation=scope["generation"], action_key=action_key)

        if looks_irreversible(command):
            announce_irreversible(
                self.ctx.db, getattr(self.ctx, "notifier", None),
                asset_id=asset_id, command=command,
                action_id=action_key, incident_id=incident_id,
            )
        try:
            with session_dispatch_guard(self.ctx.db, authority_sid, require_automatic=bool(authority_sid),
                                        asset_id=asset_id, object_id="*", incident_id=scope["incident_id"],
                                        incident_generation=scope["generation"], write_scope=scope["scope"]):
                res = await self.ctx.transport.exec_shell(
                    asset_id, command, timeout, channel=channel
                )
        except Exception as e:  # noqa: BLE001
            if getattr(e, "dispatch_not_started", False):
                if br is not None and action_key:
                    br.release_write(incident_id, action_key, confirmed_safe=True, reason=e.code)
                self._audit_write(asset_id, command, "rejected_before_dispatch", e.code, channel=channel,
                                  incident_id=scope["incident_id"], generation=scope["generation"], action_key=action_key)
                return {"ok": False, "error": e.code, "action_key": action_key,
                        **scope, "idempotent_incident": incident_id,
                        **(getattr(e, "detail", {}) if isinstance(getattr(e, "detail", {}), dict) else {})}
            if br is not None and action_key:
                br.mark_unknown(incident_id, action_key, reason=f"exception:{type(e).__name__}")
            self._audit_write(asset_id, command, "unknown", str(e)[:200], channel=channel,
                              incident_id=scope["incident_id"], generation=scope["generation"], action_key=action_key)
            return {"ok": False, "error": "exec_error", "message": str(e), "action_key": action_key,
                    **scope, "idempotent_incident": incident_id}

        state, detail = classify_exec_result(res)
        if br is not None and action_key:
            if state == "unknown":
                br.mark_unknown(incident_id, action_key, reason=detail or "unknown")
            else:
                br.complete_write(
                    incident_id,
                    action_key,
                    ok=(state == "success"),
                    result=(detail or "")[:500],
                    observed_result=True,
                )
        self._audit_write(asset_id, command, state, (detail or "")[:200], channel=channel,
                          ssh_account=getattr(res, "account", "") or "",
                          ssh_account_group=getattr(res, "account_group", "") or "",
                          incident_id=scope["incident_id"], generation=scope["generation"], action_key=action_key,
                          execution_facts={"ok": bool(res.ok), "returncode": res.returncode,
                                           "timed_out": bool(res.timed_out)})
        return {
            **_result_payload(res),
            "classified": classified,
            "exec_state": state,
            "action_key": action_key,
            "idempotent_incident": incident_id,
            **scope,
        }

    def _audit_write(self, asset_id: str, command: str, state: str, result: str,
                     *, channel: str = "write", ssh_account: str = "", ssh_account_group: str = "",
                     incident_id: str = "", generation: int = 0, action_key: str = "",
                     execution_facts: dict | None = None) -> None:
        db = getattr(self.ctx, "db", None)
        if db is None:
            return
        try:
            db.audit(
                "agent",
                "mcp_agent",
                "mcp_host_exec_write",
                asset_id=asset_id,
                incident_id=incident_id,
                action_id=action_key,
                detail={
                    "command": command[:300],
                    "state": state,
                    "result": result[:200],
                    "purpose": "execute" if channel == "write" else "investigate",
                    "ssh_account": ssh_account,
                    "ssh_account_group": ssh_account_group,
                    "incident_id": incident_id,
                    "generation": generation,
                    "session_id": getattr(self.ctx, "authority_session_id", ""),
                    "action_key": action_key,
                    **(execution_facts or {}),
                    "authority_session_id": getattr(self.ctx, "authority_session_id", ""),
                    "authority_revision": getattr(self.ctx, "authority_revision", None),
                },
                channel="mcp",
            )
        except Exception:
            pass

    # ---- metrics ----

    async def metrics_query(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query") or "").strip()
        if not query:
            raise McpToolError("bad_request", "query required")
        timeout = args.get("timeout_sec")
        try:
            timeout_f = float(timeout) if timeout is not None else 8.0
        except (TypeError, ValueError) as e:
            raise McpToolError("bad_request", "timeout_sec must be a number") from e
        prom = self.ctx.prom
        if hasattr(prom, "timeout"):
            prom.timeout = timeout_f
        from .prom import PromError
        try:
            if prom is None:
                raise PromError("not_configured")
            data = await prom.query(query)
        except (PromError, TimeoutError):
            # An optional observation source being absent is a data result, not
            # a fatal MCP exception that cancels parallel native investigations.
            return {"ok": False, "available": False, "source": "prometheus",
                    "state": "unavailable", "error": "prometheus_unavailable",
                    "optional": True, "fatal": False, "result": None,
                    "message": "Prometheus 当前未接入或查询暂不可用；这不是目标主机的故障证据。可继续查询原生检查。",
                    "next_tool": "ayana_config_check_list"}
        return {"ok": True, "result": data}

    # ---- incident ----

    def _require_incident(self, inc_id: str) -> dict[str, Any]:
        if not inc_id:
            raise McpToolError("bad_request", "incident_id required")
        inc = self.ctx.incidents.get_incident(inc_id)
        if not inc:
            raise McpToolError("not_found", inc_id)
        return inc

    async def incident_list(self, args: dict[str, Any]) -> dict[str, Any]:
        status = str(args.get("status") or "").strip()
        if status and status not in ("open", "closed"):
            raise McpToolError("bad_request", "status must be open|closed")
        limit = int(args.get("limit") or 20)
        limit = max(1, min(limit, 100))
        rows = self.ctx.incidents.list_incidents(status=status, limit=limit)
        out = []
        for r in rows:
            out.append(
                {
                    "id": r.get("id"),
                    "title": r.get("title"),
                    "status": r.get("status"),
                    "stage": r.get("stage"),
                    "asset_id": r.get("asset_id"),
                    "object_id": r.get("object_id"),
                    "severity": r.get("severity"),
                    "updated_at": r.get("updated_at"),
                    "outcome": r.get("outcome"),
                }
            )
        return {"ok": True, "incidents": out}

    async def incident_get(self, args: dict[str, Any]) -> dict[str, Any]:
        inc_id = str(args.get("incident_id") or "").strip()
        inc = self._require_incident(inc_id)
        events = inc.get("events") or []
        # 时间线摘要：保留最新 30 条
        timeline = [
            {
                "id": e.get("id"),
                "at": e.get("at"),
                "type": e.get("type"),
                "title": e.get("title"),
            }
            for e in events[:30]
        ]
        return {
            "ok": True,
            "incident": {
                "id": inc.get("id"),
                "title": inc.get("title"),
                "status": inc.get("status"),
                "stage": inc.get("stage"),
                "asset_id": inc.get("asset_id"),
                "object_id": inc.get("object_id"),
                "severity": inc.get("severity"),
                "opened_at": inc.get("created_at"),
                "updated_at": inc.get("updated_at"),
                "outcome": inc.get("outcome"),
                "need_human": inc.get("need_human"),
                "need_human_reason": inc.get("need_human_reason"),
            },
            "timeline": timeline,
            "actions": [
                {
                    "id": a.get("id"),
                    "kind": a.get("kind"),
                    "status": a.get("status"),
                    "summary": a.get("summary") or a.get("title"),
                }
                for a in (inc.get("actions") or [])[:20]
            ],
            "investigations": [
                {
                    "id": i.get("id"),
                    "created_at": i.get("created_at"),
                    "hypothesis": i.get("hypothesis"),
                    "status": i.get("status"),
                }
                for i in (inc.get("investigations") or [])[:10]
            ],
        }

    async def incident_note(self, args: dict[str, Any]) -> dict[str, Any]:
        if getattr(self.ctx, "readonly", False):
            self._audit_write("", str(args.get("incident_id") or ""), "rejected_readonly", "incident.note")
            raise McpToolError("readonly_mode_rejects_write", "incident.note disabled in readonly mode")
        inc_id = str(args.get("incident_id") or "").strip()
        text = str(args.get("text") or "").strip()
        if not text:
            raise McpToolError("bad_request", "text required")
        self._require_incident(inc_id)
        db = self.ctx.db
        if db is None:
            raise McpToolError("internal", "db not available")
        ev_id = db.event(
            "agent_note",
            _clip(text, 2000),
            incident_id=inc_id,
            payload={"source": "mcp", "via": "incident.note"},
        )
        return {"ok": True, "event_id": ev_id, "incident_id": inc_id}

    async def incident_close(self, args: dict[str, Any]) -> dict[str, Any]:
        if getattr(self.ctx, "readonly", False):
            self._audit_write("", str(args.get("incident_id") or ""), "rejected_readonly", "incident.close")
            raise McpToolError("readonly_mode_rejects_write", "incident.close disabled in readonly mode")
        inc_id = str(args.get("incident_id") or "").strip()
        reason = str(args.get("reason") or "").strip()
        if not reason:
            raise McpToolError("bad_request", "reason required")
        self._require_incident(inc_id)
        res = self.ctx.incidents.close_manual(
            inc_id, reason, actor="mcp_agent", actor_type="agent"
        )
        if not res.get("ok"):
            raise McpToolError(res.get("error") or "close_failed", reason)
        return {"ok": True, "incident_id": inc_id, "outcome": res.get("outcome")}

    # ---- knowledge ----

    async def knowledge_query(self, args: dict[str, Any]) -> dict[str, Any]:
        kb = self.ctx.knowledge
        asset_id = str(args.get("asset_id") or "").strip()
        obj = str(args.get("object") or "").strip()
        q = str(args.get("query") or "").strip()
        status = str(args.get("status") or "active").strip()
        limit = max(1, min(int(args.get("limit") or 10), 50))
        tags = args.get("tags") or []
        if isinstance(tags, str):
            tags = [tags]
        tag_set = {str(t).strip().lower() for t in tags if str(t).strip()}

        if asset_id and obj:
            docs = kb.docs_for_object(asset_id, obj, include_inactive=True)
        else:
            docs = kb.list_docs(status="", q="")
            if asset_id:
                docs = [
                    d
                    for d in docs
                    if asset_id in d.asset_ids()
                    or any(o.startswith(asset_id + ":") or o == asset_id for o in d.objects)
                ]

        if status:
            docs = [d for d in docs if d.status == status]
        if tag_set:
            docs = [d for d in docs if tag_set & {t.lower() for t in d.tags}]
        if q:
            ql = q.lower()
            docs = [
                d
                for d in docs
                if ql in " ".join([d.id, d.title, d.body, *d.tags, *d.objects]).lower()
            ]

        items = []
        for d in docs[:limit]:
            pub = d.to_public()
            # 列表不塞全文，避免撑爆上下文
            body = pub.pop("body", "")
            pub["excerpt"] = _clip(body, 400)
            items.append(pub)
        return {"ok": True, "docs": items, "revision": getattr(kb, "revision", "")}

    async def knowledge_get(self, args: dict[str, Any]) -> dict[str, Any]:
        doc_id = str(args.get("doc_id") or "").strip()
        if not doc_id:
            raise McpToolError("bad_request", "doc_id required")
        doc = self.ctx.knowledge.get(doc_id)
        if not doc:
            raise McpToolError("not_found", doc_id)
        return {"ok": True, "knowledge": doc.to_public()}

    async def knowledge_upsert(self, args: dict[str, Any]) -> dict[str, Any]:
        if getattr(self.ctx, "readonly", False):
            self._audit_write("", str(args.get("title") or "")[:80], "rejected_readonly", "knowledge.upsert")
            raise McpToolError("readonly_mode_rejects_write", "knowledge.upsert disabled in readonly mode")
        title = str(args.get("title") or "").strip()
        objects = args.get("objects") or []
        if isinstance(objects, str):
            objects = [objects]
        tags = args.get("tags") or []
        if isinstance(tags, str):
            tags = [tags]
        if not title:
            raise McpToolError("bad_request", "title required")
        if not objects:
            raise McpToolError("bad_request", "objects required")
        verified = str(args.get("verified") or "result").lower()
        try:
            res = self.ctx.knowledge.upsert(
                title=title,
                type=str(args.get("type") or "issue"),
                objects=[str(o) for o in objects],
                tags=[str(t) for t in tags],
                body=str(args.get("body") or ""),
                verified=verified,
                root_cause=str(args.get("root_cause") or ""),
                source_incident=str(args.get("source_incident") or ""),
                verified_at=str(args.get("verified_at") or ""),
                doc_id=str(args.get("doc_id") or ""),
                change_note=str(args.get("change_note") or ""),
            )
        except ValueError as e:
            raise McpToolError("bad_request", str(e)) from e
        return res

    # ---- session (P2 薄桥) ----

    def _bridge(self):
        br = getattr(self.ctx, "session_bridge", None)
        if br is None:
            raise McpToolError("unavailable", "session bridge not wired")
        return br

    async def session_get(self, args: dict[str, Any]) -> dict[str, Any]:
        inc_id = str(args.get("incident_id") or "").strip()
        if not inc_id:
            raise McpToolError("bad_request", "incident_id required")
        sid = getattr(self.ctx,"authority_session_id","")
        if sid:
            from .agent_work_scope import find_work_conflict
            mapping = self._bridge().get_mapping(inc_id)
            linked = self.ctx.db.query_one("SELECT 1 FROM session_incidents WHERE session_id=? AND incident_id=?",(sid,inc_id))
            return {"ok":True,**(mapping or {"incident_id":inc_id,"session_id":""}),
                    "current_session_id":sid,"current_session_linked":bool(linked),
                    "active_owner":find_work_conflict(self.ctx.db,sid,incident_id=inc_id),
                    "next_tool":"" if linked else "ayana_session_claim"}
        return self._bridge().ensure_session(inc_id)

    async def session_claim(self, args: dict[str, Any]) -> dict[str, Any]:
        sid = getattr(self.ctx,"authority_session_id","")
        if not sid:
            raise McpToolError("trusted_session_context_required")
        self._require_write_mode("session.claim")
        inc_id = str(args.get("incident_id") or "").strip()
        if not inc_id:
            raise McpToolError("bad_request","incident_id required")
        from .agent_work_scope import WorkScopeError,claim_incident
        try:
            return claim_incident(self.ctx.db,sid,inc_id)
        except WorkScopeError as exc:
            raise McpToolError(exc.code,str(exc),exc.detail) from exc

    async def session_write_ops(self, args: dict[str, Any]) -> dict[str, Any]:
        inc_id = str(args.get("incident_id") or "").strip()
        if not inc_id:
            raise McpToolError("bad_request", "incident_id required")
        return {"ok": True, "write_ops": self._bridge().write_ops(inc_id)}

    async def session_remote(self, args: dict[str, Any]) -> dict[str, Any]:
        sid = getattr(self.ctx,"authority_session_id","")
        if sid:
            self._require_write_mode("session.remote")
            if args.get("force_new") or str(args.get("prompt") or "").strip():
                raise McpToolError("use_current_session_input",
                    "当前任务已绑定原生会话；请在当前CLI输入新指导，工单关联使用 ayana_session_claim，不重建RID或嵌套启动任务。",
                    {"current_session_id":sid,"next_tool":"ayana_session_claim"})
            result = await self.session_claim(args)
            current = self.ctx.db.query_one("SELECT remote_session_id FROM duty_sessions WHERE id=?",(sid,))
            return {**result,"remote_session_id":current["remote_session_id"] if current else "","action":"associated_current_native"}
        if getattr(self.ctx, "readonly", False):
            self._audit_write("", str(args.get("incident_id") or ""), "rejected_readonly", "session.remote")
            raise McpToolError("readonly_mode_rejects_write", "session.remote disabled in readonly mode")
        inc_id = str(args.get("incident_id") or "").strip()
        if not inc_id:
            raise McpToolError("bad_request", "incident_id required")
        br = self._bridge()
        force = bool(args.get("force_new"))
        if force:
            return br.attach_remote(inc_id, force_new=True)
        prompt = str(args.get("prompt") or "").strip()
        if prompt:
            # 先确保存在远端，再追加 prompt
            attached = br.attach_remote(inc_id)
            if not attached.get("ok"):
                return attached
            sent = br.prompt_remote(inc_id, prompt)
            return {**attached, "prompt_result": sent}
        return br.attach_remote(inc_id)

    # ---- asset ----

    async def asset_list(self, args: dict[str, Any]) -> dict[str, Any]:
        db = self.ctx.db
        if db is None:
            raise McpToolError("internal", "db not available")
        rows = db.query(
            "SELECT id, display_name, prom_asset, host, enabled FROM assets ORDER BY id"
        )
        return {
            "ok": True,
            "assets": [
                {
                    "id": r["id"],
                    "display_name": r["display_name"],
                    "prom_asset": r["prom_asset"],
                    "host": r["host"],
                    "enabled": bool(r["enabled"]),
                }
                for r in rows
            ],
        }

    # ---- final architecture: autonomous action / ops / config ----

    def _require_session_active(self) -> None:
        """最终派发点统一检查：暂停/删除中的会话不得再派发任何执行（含读通道）。"""
        authority = getattr(self.ctx, "effective_permissions", {})
        if authority.get("lifecycle_block"):
            raise McpToolError(
                authority["lifecycle_block"],
                "当前会话已暂停或正在删除；请在原会话明确恢复后继续。",
                {"effective_permissions": authority},
            )

    def _require_write_mode(self, tool: str) -> None:
        authority = getattr(self.ctx,"effective_permissions",{})
        if authority.get("lifecycle_block"):
            raise McpToolError(authority["lifecycle_block"],"当前会话已暂停或正在删除；请在原会话明确恢复后继续。",{"effective_permissions":authority})
        if getattr(self.ctx, "readonly", False):
            self._audit_write("", "", "rejected_readonly", tool)
            raise McpToolError("readonly_mode_rejects_write", f"当前会话为只读，拒绝 {tool}；请核对当前会话权限。",{"effective_permissions":authority})

    async def ops_constraints(self, args: dict[str, Any]) -> dict[str, Any]:
        c = getattr(self.ctx, "constraints", None)
        if c is None:
            raise McpToolError("unavailable", "constraints not wired")
        from .ops_constraints import GUIDES
        current = c.current()
        category = args.get("category", "core")
        if category not in {"core","checks",*GUIDES}:
            raise McpToolError("invalid_category",dispatch_not_started=True)
        if category != "checks":
            response = {"ok":True,"category":category,"constraints":current if category=="core" else {"text":GUIDES[category]},"categories":["core","execution","cloud","checks","panels"]}
        else:
            from .formspec import get_form
            form = get_form("checks")
            command_field = next(field for field in form["fields"] if field["name"] == "params.cmd")
            response = {"ok": True, "category":"checks", "native_checks": {
                "requires_prometheus": False, "list_tool": "ayana_config_check_list",
                "command_programs": command_field.get("allowed_programs", []),
                "command_boundary": form.get("command_boundary", {}),
                "params": {"service": {"unit": "nginx.service"},
                           "port": {"protocol": "tcp", "port": 443},
                           "command": {"argv": ["curl", "-q", "-fsS", "https://example.com/health"]}},
            }}
        import hashlib
        response["version"] = hashlib.sha256(json.dumps(response,sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:16]
        if args.get("if_version") == response["version"]:
            return {"ok":True,"not_modified":True,"category":category,"version":response["version"]}
        return response

    async def ops_loop_status(self, args: dict[str, Any]) -> dict[str, Any]:
        loop = getattr(self.ctx, "ops_loop", None)
        inc_id = str(args.get("incident_id") or "").strip()
        if loop is None:
            raise McpToolError("unavailable", "ops_loop not wired")
        if not inc_id:
            raise McpToolError("bad_request", "incident_id required")
        return {"ok": True, "loop": loop.observed_status(inc_id)}

    async def config_prom_target_add(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require_write_mode("config.prom_target_add")
        pc = getattr(self.ctx, "promconfig", None)
        if pc is None:
            raise McpToolError("unavailable", "promconfig not wired")
        try:
            options = {"probe": args["probe"]} if "probe" in args else {}
            return await pc.add_target(
                address=str(args.get("address") or ""),
                labels=args.get("labels") or {},
                actor="mcp_agent",
                **options,
            )
        except Exception as e:  # noqa: BLE001
            raise self._promconfig_error(e) from e

    async def config_prom_target_update(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require_write_mode("config.prom_target_update")
        pc = getattr(self.ctx, "promconfig", None)
        if pc is None:
            raise McpToolError("unavailable", "promconfig not wired")
        try:
            return await pc.update_target(
                address=str(args.get("address") or ""),
                new_address=args.get("new_address") or None,
                labels=args.get("labels"),
                actor="mcp_agent",
            )
        except Exception as e:  # noqa: BLE001
            raise self._promconfig_error(e) from e

    async def config_prom_target_delete(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require_write_mode("config.prom_target_delete")
        pc = getattr(self.ctx, "promconfig", None)
        if pc is None:
            raise McpToolError("unavailable", "promconfig not wired")
        try:
            return await pc.delete_target(
                address=str(args.get("address") or ""),
                actor="mcp_agent",
            )
        except Exception as e:  # noqa: BLE001
            raise self._promconfig_error(e) from e

    @staticmethod
    def _promconfig_error(exc: Exception) -> McpToolError:
        code = str(getattr(exc, "code", "promconfig_failed"))
        preflight = (getattr(exc, "dispatch_not_started", False) or code.startswith("bad_") or
                     code in {"job_not_managed", "target_exists", "target_not_found", "file_sd_invalid_json", "yaml_unsupported", "probe_job_conflict"})
        return McpToolError(code, str(exc)[:300],
                            {"execution_facts": getattr(exc, "execution_facts", {})},
                            dispatch_not_started=bool(preflight))

    def _checks_service(self):
        svc = getattr(self.ctx, "checks", None)
        if svc is not None:
            return svc
        from .checks import CheckService
        if self.ctx.db is None:
            raise McpToolError("unavailable", "checks not wired")
        return CheckService(self.ctx.db, self.ctx.transport,
                            notifier=self.ctx.notifier, incidents=self.ctx.incidents)

    async def config_check_list(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            items = self._checks_service().list_checks(str(args.get("asset_id") or ""))
            return {"ok": True, "checks": items}
        except Exception as e:  # noqa: BLE001
            raise McpToolError(getattr(e, "code", "check_failed"), str(e)[:300]) from e

    async def config_check_add(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require_write_mode("config.check_add")
        try:
            item = self._checks_service().create_check(
                asset_id=args.get("asset_id", ""),
                kind=args.get("kind", ""),
                name=args.get("name", ""),
                params=args.get("params", {}),
                expect=args.get("expect"),
                interval_sec=args.get("interval_sec", 60),
                fail_threshold=args.get("fail_threshold", 2),
                severity=args.get("severity", "warning"),
                actor="mcp_agent",
            )
            return {"ok": True, "check": item}
        except Exception as e:  # noqa: BLE001
            detail = {
                "issues": getattr(e, "issues", None),
                "missing": getattr(e, "missing", None),
                "expected_params": {"service": {"unit": "nginx.service"},
                                    "port": {"protocol": "tcp", "port": 443},
                                    "command": {"argv": ["true"]}},
                "expected_expect": {"service": {"active_state": "active"},
                                    "port": {}, "command": {"exit_code": 0}},
            }
            raise McpToolError(
                getattr(e, "code", "check_validation_failed"), str(e)[:300], detail,
                dispatch_not_started=getattr(e, "dispatch_not_started", False),
            ) from e

    async def config_check_update(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require_write_mode("config.check_update")
        allowed = ("name", "params", "expect", "interval_sec", "fail_threshold", "severity", "enabled")
        fields = {k: args[k] for k in allowed if k in args}
        try:
            item = self._checks_service().update_check(
                str(args.get("id") or ""), actor="mcp_agent", **fields
            )
            return {"ok": True, "check": item}
        except Exception as e:  # noqa: BLE001
            raise McpToolError(getattr(e, "code", "check_failed"), str(e)[:300],
                               {"issues": getattr(e, "issues", None)},
                               dispatch_not_started=getattr(e, "dispatch_not_started", False)) from e

    async def config_check_delete(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require_write_mode("config.check_delete")
        try:
            self._checks_service().delete_check(str(args.get("id") or ""), actor="mcp_agent")
            return {"ok": True}
        except Exception as e:  # noqa: BLE001
            raise McpToolError(getattr(e, "code", "check_failed"), str(e)[:300],
                               dispatch_not_started=getattr(e, "dispatch_not_started", False)) from e


def tool_result(ok: bool, data: dict[str, Any] | None = None, error: str = "") -> dict[str, Any]:
    """统一工具返回，便于 MCP content 序列化。"""
    if ok:
        return {"ok": True, **(data or {})}
    return {"ok": False, "error": error or "failed"}
