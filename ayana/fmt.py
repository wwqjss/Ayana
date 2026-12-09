"""通知格式：人类可读，不暴露内部 ID。

完整 ID / 技术细节在 Web 事件详情和审计里。
中文词表唯一来源：ZH_* 只在本模块定义，其他模块 import。
"""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
import re

CST = timezone(timedelta(hours=8))

# resolved 统一为「已恢复」（与 fmt_incident_resolved 文案一致）
ZH_STATUS = {"open": "处理中", "resolved": "已恢复", "closed": "已关闭"}
ZH_STAGE = {
    "pending": "待调查",
    "watching": "观察中",
    "done": "完成",
    "need_human": "需人工",
}
ZH_STATE = {
    "proposed": "已提案", "approved": "已批准", "dispatched": "已派发",
    "success": "成功", "failure": "失败", "unknown": "结果未知",
    "cancelled": "已取消", "expired": "已过期",
}
ZH_ALERT = {
    "NodeHostDown": "主机不可达",
    "TargetDown": "服务不可达",
    "PrometheusJobMissing": "采集丢失",
    "DiskUsageHigh": "磁盘过高",
    "MemoryLow": "内存不足",
}
# 事件类型 → 中文（timeline / 通知共用）
ZH_EVENT = {
    "incident_opened": "发现异常",
    "alert_fired": "告警触发",
    "alert_resolved": "告警恢复",
    "alert_resolved_hold": "告警恢复但义务未清",
    "episode_attached": "告警并入事件",
    "verified_recovered": "验证通过",
    "verify_not_passed": "验证未通过",
    "incident_resolved": "事件解决",
    "incident_reopened": "事件复发",
    "incident_closed": "事件关闭",
    "reconcile_not_seen": "对账未见",
    "reconcile_observed": "对账观察",
    "generation_bumped": "轮次递增",
    "check_failed": "检查失败",
    "check_recovered": "检查恢复",
    "incident_refired": "告警复发",
    "need_human": "需要人工",
    "stage_changed": "阶段变化",
    "recovery_claim_awaiting_evidence": "等待恢复证据",
}


def _t(ts: float | None) -> str:
    if not ts:
        return "刚刚"
    return datetime.fromtimestamp(ts, CST).strftime("%m-%d %H:%M")


def alert_name(text: str) -> str:
    for en, cn in ZH_ALERT.items():
        text = text.replace(en, cn)
    return text


def fmt_incident_open(inc: dict, *, at: float | None = None, refire: bool = False) -> str:
    """新事件 / 复发通知。at 用当前问题时间，不用 created_at（复发时才是今天）。"""
    target, problem = _incident_subject(inc)
    return (f"{'再次告警' if refire else '发现异常'} · {target}\n"
            f"问题：{problem}\n"
            f"时间：{_t(at if at is not None else inc.get('occurrence_started_at') or inc.get('created_at'))}")


def _incident_subject(inc: dict) -> tuple[str, str]:
    asset, obj = str(inc.get("asset_id") or ""), str(inc.get("object_id") or "")
    target = " / ".join(dict.fromkeys(part for part in (asset, obj) if part)) or "监测目标"
    title = str(inc.get("title") or "")
    # Titles produced by checks already include the target. Render it only once.
    prefix = r"^\s*" + re.escape(asset) + r"\s*/\s*" + re.escape(obj) + r"\s*[:：]\s*" if asset and obj else ""
    problem = re.sub(prefix, "", title) if prefix else title
    for candidate in (target, obj, asset):
        if candidate and problem.startswith(candidate + ": "):
            problem = problem[len(candidate)+2:]
    return target, alert_name(problem).strip() or "监测发现异常"


def fmt_incident_resolved(inc: dict) -> str:
    target, problem = _incident_subject(inc)
    recovery = {"服务不可达":"服务已恢复可达", "主机不可达":"主机已恢复可达", "探测目标不可达":"探测已恢复正常",
                "磁盘过高":"磁盘使用率已恢复正常", "内存不足":"内存状态已恢复正常",
                "采集丢失":"指标采集已恢复"}.get(problem)
    started = inc.get("occurrence_started_at") or inc.get("created_at")
    ended = inc.get("resolved_at")
    duration = ""
    if started and ended and ended >= started:
        seconds = int(ended-started)
        duration = f"\n本次持续：{seconds//3600} 小时 {(seconds%3600)//60} 分钟" if seconds>=3600 else f"\n本次持续：{seconds//60} 分钟 {seconds%60} 秒"
    return (f"已恢复 · {target}\n"
            + (f"结果：{recovery}" if recovery else f"结果：此前异常已解除\n原告警：{problem}")
            + f"\n恢复时间：{_t(ended)}" + duration)


def fmt_escalate(inc: dict, reason: str, llm_summary: str = "") -> str:
    """找人通知。reason 是人类可读的原因。"""
    zh_reason = readable_reason(reason)
    body = (
        f"需要你处理\n"
        f"{alert_name(inc.get('title', ''))}\n"
        f"资产: {inc.get('asset_id', '?')} / 对象: {inc.get('object_id', '?')}\n"
        f"原因: {zh_reason}"
    )
    if llm_summary:
        body += f"\n分析: {llm_summary[:80]}"
    return body


def readable_reason(reason: str) -> str:
    """通知只显示可读原因，完整判据保留在事件与审计。"""
    reasons = {
        "fresh_failed_probe": "等待最新的失败探测结果",
        "control_plane_object": "控制面服务需要人工处理",
        "verify_failed": "恢复验证未通过，请查看事件详情",
        "unsupported_verification_profile": "该对象尚未配置恢复验证",
        "recovery_evidence_timeout": "恢复证据缺失超时，需人工确认恢复状态",
    }
    for key, value in reasons.items():
        if key in reason:
            return value
    if re.search(r"[㐀-鿿]", reason) and not re.search(r"(?:act|inc|rb)_[A-Za-z0-9_-]+", reason):
        return reason
    return "请查看事件详情"
