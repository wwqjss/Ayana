"""User-facing work items, independent of chat visibility and business health."""
from __future__ import annotations

import json
from .db import now


def native_unknown_sessions(db):
    """An unconfirmed native task remains actionable even without a host write."""
    return db.query("SELECT s.id,s.last_activity_at FROM duty_sessions s WHERE s.deleted_at=0 AND ("
                    " EXISTS (SELECT 1 FROM agent_runtime_bindings b WHERE b.session_id=s.id AND (b.state='unknown' OR b.receipt_status='unknown'))"
                    " OR EXISTS (SELECT 1 FROM agent_native_submissions n WHERE n.session_id=s.id AND n.state='unknown')"
                    " OR EXISTS (SELECT 1 FROM agent_runtime_receipts r WHERE r.session_id=s.id AND r.status='unknown'))")


def attention_items(db, *, session_visible=lambda session: True, asset_ids=None):
    sessions = {r["id"]: dict(r) for r in db.query("SELECT * FROM duty_sessions")}
    items = {}

    def add(key, title, reason, *, sid="", incident_id="", at=0, kind="execution"):
        if sid and (sid not in sessions or not session_visible(sessions[sid])):
            return
        item = items.setdefault(key, {"id": key, "title": title, "reasons": [], "session_id": sid,
                                      "incident_id": incident_id, "updated_at": at, "kind": kind})
        if reason not in item["reasons"]:
            item["reasons"].append(reason)
        item["updated_at"] = max(item["updated_at"], at)
        if incident_id and not item["incident_id"]:
            item["incident_id"] = incident_id

    for session in sessions.values():
        sid = session["id"]
        if session["deleted_at"]:
            continue
        if session["delete_requested_at"]:
            add("session:"+sid, session["title"], session["delete_stop_error"] or "会话已移除，任务停止或执行结果仍待确认",
                sid=sid, at=session["delete_requested_at"], kind="cleanup")
        elif (session["status"] == "open" and not session["paused_at"]
              and session["remote_status"] in ("error", "missing")
              and (session["last_activity_at"] >= now()-86400 or db.query_one(
                  "SELECT 1 FROM session_incidents s JOIN incidents i ON i.id=s.incident_id WHERE s.session_id=? AND i.status='open'",(sid,)))):
            add("session:"+sid, session["title"], "会话执行异常，请查看任务记录", sid=sid, at=session["last_activity_at"])
    for row in native_unknown_sessions(db):
        sid=row["id"]
        add("session:"+sid,sessions[sid]["title"],"任务执行状态尚未确认，请查看执行记录",sid=sid,at=row["last_activity_at"])
    for row in db.query("SELECT * FROM session_write_ops WHERE status='unknown'"):
        sid, iid = row["session_id"] or "", row["incident_id"] or ""
        if not sid and asset_ids is not None and row["target"] not in asset_ids:
            continue
        add("session:"+sid if sid else "write:"+row["id"], sessions.get(sid, {}).get("title") or "执行结果待确认",
            "存在未确认的执行结果，防重复执行保护仍生效", sid=sid, incident_id=iid if not iid.startswith("_") else "", at=row["updated_at"])
    for row in db.query("SELECT * FROM actions WHERE state IN ('proposed','unknown')"):
        try:
            sid = json.loads(row["params_json"] or "{}").get("_ayana_session_id", "")
        except (ValueError, AttributeError):
            sid = ""
        if not sid and asset_ids is not None and row["asset_id"] not in asset_ids:
            continue
        add("session:"+sid if sid else "incident:"+row["incident_id"], sessions.get(sid, {}).get("title") or "执行事项",
            "执行结果待确认" if row["state"] == "unknown" else "存在待处理的历史操作",
            sid=sid, incident_id=row["incident_id"], at=row["created_at"])
    for row in db.query("SELECT * FROM incidents WHERE status='open' AND need_human=1"):
        if asset_ids is not None and row["asset_id"] and row["asset_id"] not in asset_ids:
            continue
        existing = next((item for item in items.values() if item["incident_id"] == row["id"]), None)
        if existing:
            existing["reasons"].append("关联事件需要人工处理")
        else:
            add("incident:"+row["id"], row["title"], "需要人工处理，请查看事件详情", incident_id=row["id"], at=row["updated_at"], kind="incident")
    return sorted(items.values(), key=lambda item: item["updated_at"], reverse=True)


def monitoring_summary(assets):
    counts = {"healthy": 0, "failed": 0, "unknown": 0, "total": len(assets)}
    for asset in assets:
        state = (asset.get("health_dot") or asset.get("health") or {}).get("state", "unknown")
        key = "healthy" if state in ("ok", "healthy") else "failed" if state in ("bad", "unhealthy") else "unknown"
        counts[key] += 1
    state = "bad" if counts["failed"] else "warn" if counts["unknown"] else "ok" if counts["total"] else "unknown"
    return {**counts, "state": state, "label": {"bad": "存在故障", "warn": "观测不全", "ok": "正常", "unknown": "暂无数据"}[state]}
