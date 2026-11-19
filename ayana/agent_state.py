"""首页 Agent 卡片六态。

状态机按严重度取先：已停用 > 异常 > 等待审批 > 受阻 > 执行中 > 空闲。
判定只认事实源（任务/动作/工单/运行时），不认会话 remote_status——
那是远端绑定活性，视图释放后不会回收，不能当「在跑」信号。
"""

from __future__ import annotations

from typing import Any

from .db import Database

# key / 显示名 / 取值类
AGENT_STATES: dict[str, tuple[str, str]] = {
    "disabled": ("已停用", "dim"),
    "faulted": ("任务异常", "bad"),
    "awaiting_approval": ("等待审批", "warn"),
    "blocked": ("受阻", "block"),
    "running": ("执行中", "info"),
    "idle": ("空闲", "ok"),
}

APPROVAL_PREFIX = "awaiting_approval:"
# 远端错误的“现役”窗口：近期有活动，或仍挂着未结工单，才算执行面故障
FAULT_FRESH_SEC = 86400.0


def _count(db: Database, sql: str, params: tuple = ()) -> int:
    row = db.query_one(sql, params)
    return int(row["n"] or 0) if row else 0


def compute_agent_state(db: Database, *, autonomy_enabled: bool = True,
                        now_ts: float | None = None) -> dict[str, Any]:
    if not autonomy_enabled:
        key = "disabled"
        detail = "自治功能已关闭"
    else:
        key, detail = _classify(db, now_ts)
    label, cls = AGENT_STATES[key]
    return {"state": key, "label": label, "cls": cls, "detail": detail}


def _classify(db: Database, now_ts: float | None) -> tuple[str, str]:
    from .db import now as _now

    t = now_ts if now_ts is not None else _now()
    # 异常：在办会话的执行面故障（远端丢失/出错）——仅限现役，
    # 历史脏状态（久未活动且无未结工单）不冒充现行故障
    faulted = _count(
        db,
        "SELECT COUNT(*) AS n FROM duty_sessions s"
        " WHERE s.deleted_at=0 AND s.delete_requested_at=0 AND s.paused_at=0 AND s.status='open'"
        " AND s.remote_status IN ('error','missing')"
        " AND (s.last_activity_at>=? OR EXISTS ("
        "   SELECT 1 FROM session_incidents si JOIN incidents i ON i.id=si.incident_id"
        "   WHERE si.session_id=s.id AND i.status='open'))",
        (t - FAULT_FRESH_SEC,),
    )
    if faulted:
        return "faulted", f"{faulted} 个会话执行面故障"

    # 等待审批：有操作等人工授权
    proposed = _count(db, "SELECT COUNT(*) AS n FROM actions WHERE state='proposed'")
    approval_waits = _count(
        db,
        "SELECT COUNT(*) AS n FROM incidents WHERE status='open' AND need_human=1"
        " AND need_human_reason LIKE ?",
        (APPROVAL_PREFIX + "%",),
    )
    if proposed or approval_waits:
        return "awaiting_approval", f"{proposed + approval_waits} 项操作待授权"

    # 受阻：需人工处理的工单（非授权类）/ 执行结果待核销
    need_human = _count(
        db,
        "SELECT COUNT(*) AS n FROM incidents WHERE status='open' AND need_human=1",
    )
    unknown_writes = _count(
        db, "SELECT COUNT(*) AS n FROM session_write_ops WHERE status='unknown'",
    )
    from .workspace_status import native_unknown_sessions
    unknown_tasks = len(native_unknown_sessions(db))
    if need_human or unknown_writes or unknown_tasks:
        parts = []
        if need_human:
            parts.append(f"{need_human} 个工单需人工处理")
        if unknown_writes:
            parts.append(f"{unknown_writes} 项执行结果待核销")
        if unknown_tasks:
            parts.append(f"{unknown_tasks} 个任务状态待确认")
        return "blocked", "，".join(parts)

    # 执行中：调查任务在途 / 提交恢复在途 / 运行时排队执行
    running_jobs = _count(
        db,
        "SELECT COUNT(*) AS n FROM investigation_jobs j"
        " JOIN incidents i ON i.id=j.incident_id"
        " WHERE i.status='open' AND j.generation=i.generation"
        " AND j.status IN ('queued','running')",
    )
    submitting = _count(
        db,
        "SELECT COUNT(*) AS n FROM agent_native_submissions"
        " WHERE state IN ('submitting','recovering')",
    )
    runtime_busy = _count(
        db,
        "SELECT COUNT(*) AS n FROM agent_runtime_bindings b"
        " JOIN duty_sessions s ON s.id=b.session_id"
        " WHERE s.deleted_at=0 AND s.status='open'"
        " AND b.receipt_status IN ('queued','pending','accepted','running')",
    )
    if running_jobs or submitting or runtime_busy:
        return "running", f"{running_jobs + submitting + runtime_busy} 项任务进行中"

    return "idle", "正常待命"
