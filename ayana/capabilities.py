"""控制台能力目录（只读/写区分，供账号角色鉴权）。

无 Agent 版本仅保留控制台与消息查询所需的固定能力名；
不存在可执行模板或自动处置能力。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Capability:
    name: str
    kind: str  # read|write
    description: str


CAPABILITIES: dict[str, Capability] = {
    "asset.summary": Capability("asset.summary", "read", "查看资产与主机健康摘要"),
    "probe.status": Capability("probe.status", "read", "查看探测与检查状态"),
    "monitor.read": Capability("monitor.read", "read", "查看监控面板与指标"),
    "promconfig.read": Capability("promconfig.read", "read", "查看 Prometheus 配置"),
    "promconfig.write": Capability("promconfig.write", "write", "管理 Prometheus 配置与告警规则"),
    "notify.read": Capability("notify.read", "read", "查看通知渠道与发件箱"),
    "notify.write": Capability("notify.write", "write", "管理通知渠道"),
}


def get_capability(name: str) -> Capability:
    try:
        return CAPABILITIES[name]
    except KeyError:
        raise KeyError(name) from None


def list_capabilities() -> list[dict]:
    return [
        {"name": c.name, "kind": c.kind, "description": c.description}
        for c in CAPABILITIES.values()
    ]
