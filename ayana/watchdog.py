"""停滞工单巡检安全网（watchdog）。

不变量：任何未关单不得无声烂掉——超过巡检间隔无实质进展即触发一次复核。
- 复核 = 重踢恢复证据门（reconcile / on_episode_resolved，绿判可带证据自动收尾）
        + 只读调查（investigator.offer），不做其他自动处置
- 纯等待事件不计实质进展，巡检自身的记账同样不计
- 连续 FRUITLESS_LIMIT 轮无进展：提醒一次并退避（有效间隔 x BACKOFF_FACTOR）
"""

from __future__ import annotations

import logging
from typing import Any

from .db import Database, now

log = logging.getLogger("ayana.watchdog")

DEFAULT_INTERVAL_SEC = 3600.0
MIN_INTERVAL_SEC = 300.0
MAX_INTERVAL_SEC = 86400.0
FRUITLESS_LIMIT = 3
BACKOFF_FACTOR = 4.0

# 不算实质进展的事件：纯等待 + 巡检记账 + 预算耗尽/拒绝执行
NOISE_TYPES = (
    "recovery_claim_awaiting_evidence",
    "watchdog_review",
    "watchdog_backoff",
    "investigation_exhausted",
)


class Watchdog:
    def __init__(self, db: Database, incidents: Any, *, investigator=None, notifier=None):
        self.db = db
        self.incidents = incidents
        self.investigator = investigator
        self.notifier = notifier

    def interval_sec(self) -> float:
        row = self.db.query_one(
            "SELECT value FROM agent_settings WHERE key='watchdog_interval_sec'"
        )
        try:
            v = float(row["value"]) if row else DEFAULT_INTERVAL_SEC
        except (TypeError, ValueError):
            v = DEFAULT_INTERVAL_SEC
        return min(MAX_INTERVAL_SEC, max(MIN_INTERVAL_SEC, v))

    def _last_progress_at(self, inc_id: str, created_at: float) -> float:
        placeholders = ",".join("?" for _ in NOISE_TYPES)
        row = self.db.query_one(
            f"SELECT COALESCE(MAX(at),0) AS t FROM events"
            f" WHERE incident_id=? AND type NOT IN ({placeholders})",
            (inc_id, *NOISE_TYPES),
        )
        return max(float(row["t"] or 0), float(created_at or 0))

    def _fruitless_reviews(self, inc_id: str, last_progress: float) -> int:
        row = self.db.query_one(
            "SELECT COUNT(*) AS n FROM events WHERE incident_id=?"
            " AND type='watchdog_review' AND at>?",
            (inc_id, last_progress),
        )
        return int(row["n"] or 0) if row else 0

    def _last_review_at(self, inc_id: str) -> float:
        row = self.db.query_one(
            "SELECT COALESCE(MAX(at),0) AS t FROM events"
            " WHERE incident_id=? AND type='watchdog_review'",
            (inc_id,),
        )
        return float(row["t"] or 0) if row else 0.0

    def stalled(self, *, now_ts: float | None = None) -> list[dict[str, Any]]:
        t = now_ts if now_ts is not None else now()
        interval = self.interval_sec()
        out: list[dict[str, Any]] = []
        for inc in self.db.query("SELECT * FROM incidents WHERE status='open'"):
            last_progress = self._last_progress_at(inc["id"], inc["created_at"])
            fruitless = self._fruitless_reviews(inc["id"], last_progress)
            eff = interval * (BACKOFF_FACTOR if fruitless >= FRUITLESS_LIMIT else 1.0)
            if t - last_progress < interval:
                continue
            last_review = self._last_review_at(inc["id"])
            if last_review and t - last_review < eff:
                continue
            out.append({
                "incident": dict(inc),
                "last_progress": last_progress,
                "fruitless": fruitless,
                "effective_interval": eff,
            })
        return out

    def sweep(self, *, now_ts: float | None = None) -> list[str]:
        t = now_ts if now_ts is not None else now()
        reviewed: list[str] = []
        for item in self.stalled(now_ts=t):
            inc = item["incident"]
            inc_id = inc["id"]
            fruitless = item["fruitless"]
            try:
                self._event_at(
                    t,
                    "watchdog_review",
                    "巡检复核",
                    inc_id,
                    {"fruitless": fruitless, "last_progress": item["last_progress"]},
                )
                reviewed.append(inc_id)
                if fruitless + 1 == FRUITLESS_LIMIT:
                    self._notify_stalled(inc, fruitless + 1, at=t)
                self._reverify(inc_id)
                if self.investigator is not None:
                    self.investigator.offer(inc_id)
            except Exception:
                log.exception("watchdog sweep failed for %s", inc_id)
        return reviewed

    def _event_at(self, t: float, type_: str, title: str, inc_id: str, payload: dict) -> None:
        """记账事件按巡检时点落戳，保证退避节拍与停滞判定同一时间线。"""
        ev_id = self.db.event(type_, title, incident_id=inc_id, payload=payload)
        if ev_id:
            self.db.execute("UPDATE events SET at=? WHERE id=?", (t, ev_id))

    def _reverify(self, inc_id: str) -> None:
        """重踢恢复证据门：绿判可带证据自动收尾（含 need_human 的等待确认类）。"""
        try:
            self.incidents.reconcile(inc_id)
        except Exception:
            log.exception("watchdog reconcile failed for %s", inc_id)
        if self._status(inc_id) != "open":
            return
        for ep in self.db.query(
            "SELECT id FROM alert_episodes WHERE incident_id=? AND status='resolved'",
            (inc_id,),
        ):
            try:
                self.incidents.on_episode_resolved(ep["id"])
            except Exception:
                log.exception("watchdog evidence recheck failed for %s/%s", inc_id, ep["id"])
            if self._status(inc_id) != "open":
                return

    def _status(self, inc_id: str) -> str:
        row = self.db.query_one("SELECT status FROM incidents WHERE id=?", (inc_id,))
        return str(row["status"]) if row else ""

    def _notify_stalled(self, inc: dict[str, Any], rounds: int, *, at: float | None = None) -> None:
        body = (
            f"巡检提醒\n{inc.get('title') or inc.get('id')}\n"
            f"已复核 {rounds} 轮仍无进展，巡检已退避，建议人工关注。"
        )
        try:
            self._event_at(
                at if at is not None else now(),
                "watchdog_backoff",
                f"巡检退避 {inc.get('id')}",
                inc["id"],
                {"rounds": rounds, "body": body},
            )
        except Exception:
            log.warning("watchdog_backoff event failed for %s", inc.get("id"), exc_info=True)
        if not self.notifier:
            return
        try:
            self.notifier.enqueue(
                dedup_key=f"wd:{inc['id']}:{rounds}", target="", body=body,
            )
        except Exception:
            log.warning("watchdog notice failed for %s", inc.get("id"), exc_info=True)
