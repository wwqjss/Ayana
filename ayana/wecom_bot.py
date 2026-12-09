"""企业微信机器人：统一消息入口 + 命令分发 + 频道适配。

- `@Ayana /alert`（或 `/告警`）→ 查询正在告警的事务（当前未恢复事件）
- 其他输入 → 用法提示；不经过任何模型

同时从收消息帧里提取并登记可推送目标（群 chatid / 单聊 userid），供 Web 勾选。
入站/回复写入消息记录（可观测）。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from .db import Database
from .fmt import ZH_STAGE, ZH_STATUS
from .incidents import IncidentService
from .notify import Notifier

log = logging.getLogger("ayana.wecom")

# 唤醒词：@Ayana / @ayana / Ayana（行首或 @ 后）；@ 可省略
WAKE_RE = re.compile(
    r"^(?:@?(?:Ayana|ayana|AYANA)\b[\s:：]*)(.*)$",
    re.DOTALL,
)

USAGE = "用法: @Ayana /alert 查询正在告警的事务"

# 目标不可用与无权限统一文案（防资产枚举）
ERR_TARGET_UNAVAILABLE = "目标不可用或无访问权限"

ALERT_CMDS = frozenset({"/alert", "/告警"})


@dataclass
class ParsedEntry:
    """解析结果。"""

    kind: str  # slash | empty | unknown
    text: str = ""
    slash_cmd: str = ""
    error: str = ""
    error_hint: str = ""


def parse_entry(raw: str) -> ParsedEntry:
    """解析统一消息入口，不接触资产库、不做权限判定。"""
    text = (raw or "").strip()
    if not text:
        return ParsedEntry(kind="empty")
    m = WAKE_RE.match(text)
    if m:
        text = m.group(1).strip()
    if not text:
        return ParsedEntry(kind="unknown", error="unknown", error_hint=USAGE)
    if not text.startswith("/"):
        return ParsedEntry(kind="unknown", error="unknown", error_hint=USAGE)
    parts = text.split()
    return ParsedEntry(
        kind="slash",
        text=text,
        slash_cmd=parts[0].lower(),
    )


def error_reply(code: str, hint: str = "") -> str:
    """生成不泄露资产信息的错误回复。"""
    if code in ("denied", "not_found", "bad_host"):
        return ERR_TARGET_UNAVAILABLE
    return hint or USAGE


def _zstatus(s: str) -> str:
    return ZH_STATUS.get(s, s)


def _zstage(s: str) -> str:
    return ZH_STAGE.get(s, s)


class WeComBot:
    """把 aibot 消息接到 Ayana 业务层，并发现推送目标。

    - 身份：from.userid → subject wecom_user
    - 权限：仅本渠道配置的管理员可查询
    - 发现：群聊记 chatid，单聊记 userid；可在 Web「已发现的推送目标」勾选保存
    """

    def __init__(
        self,
        db: Database,
        incidents: IncidentService,
        notifier: Notifier,
        *,
        aibot_manager: Any = None,
        channel_store: Any = None,
        mlog: Any = None,
        admin_wecom_users: list[str] | tuple[str, ...] = (),
    ):
        self.db = db
        self.incidents = incidents
        self.notifier = notifier
        self.aibot = aibot_manager
        self.channel_store = channel_store
        self.mlog = mlog
        self.admin_wecom_users = frozenset(
            u.strip() for u in admin_wecom_users if isinstance(u, str) and u.strip()
        ) if isinstance(admin_wecom_users, (list, tuple)) else frozenset()

    # ---- 命令分发（唯一只读查询）----

    def _is_channel_admin(self, actor_type: str, actor_id: str, channel_id: str = "") -> bool:
        if not actor_id or actor_type != "wecom_user":
            return False
        if actor_id in self.admin_wecom_users:
            return True
        store = getattr(self, "channel_store", None)
        return bool(store and channel_id and store.is_aibot_admin(channel_id, actor_id))

    async def dispatch(self, text: str, *, user_id: str, group_id: str = "",
                       actor_type: str = "wecom_user", channel: str = "wecom_aibot",
                       channel_id: str = "") -> str:
        entry = parse_entry(text)
        if entry.kind == "empty":
            return ""
        if entry.kind == "unknown":
            return error_reply(entry.error, entry.error_hint)
        cmd = entry.slash_cmd
        if cmd not in ALERT_CMDS:
            return USAGE
        if not self._is_channel_admin(actor_type, user_id, channel_id):
            return ERR_TARGET_UNAVAILABLE
        try:
            return self._alert_text()
        except Exception as e:
            log.exception("command failed")
            return f"错误: {e}"

    def _alert_text(self) -> str:
        """查询正在告警的事务（当前未恢复事件）。"""
        rows = self.incidents.list_incidents(status="open", limit=20)
        if not rows:
            return "当前没有正在告警的事务"
        lines = ["正在告警的事务:"]
        for r in rows:
            flag = "需人工 " if r.get("need_human") else ""
            lines.append(
                f"{flag}{r['id']} [{_zstage(r['stage'])}/{_zstatus(r['status'])}] {str(r.get('title') or '')[:50]}"
            )
        return "\n".join(lines)

    # ---- 频道适配 ----

    def _discover(self, channel_id: str, body: dict) -> None:
        if not self.channel_store:
            return
        chatid = str(body.get("chatid") or "").strip()
        chattype = str(body.get("chattype") or "").strip()
        from_ = body.get("from") or {}
        user_id = str(from_.get("userid") or "").strip()
        msgtype = str(body.get("msgtype") or "")
        try:
            if chattype == "group" and chatid:
                self.channel_store.record_seen_target(
                    channel_id,
                    target_id=chatid,
                    chattype="group",
                    userid=user_id,
                    msgtype=msgtype,
                )
            elif chattype == "single" and user_id:
                self.channel_store.record_seen_target(
                    channel_id,
                    target_id=user_id,
                    chattype="single",
                    userid=user_id,
                    msgtype=msgtype,
                )
            elif chatid:
                self.channel_store.record_seen_target(
                    channel_id,
                    target_id=chatid,
                    chattype=chattype or "",
                    userid=user_id,
                    msgtype=msgtype,
                )
            elif user_id:
                self.channel_store.record_seen_target(
                    channel_id,
                    target_id=user_id,
                    chattype=chattype or "single",
                    userid=user_id,
                    msgtype=msgtype,
                )
        except Exception:
            log.exception("record_seen_target failed")

    def _channel_name(self, channel_id: str) -> str:
        try:
            meta = self.channel_store.get_meta(channel_id) if self.channel_store else None
            return (meta or {}).get("name") or ""
        except Exception:
            return ""

    async def on_channel_frame(self, channel_id: str, frame: dict) -> None:
        cmd = str(frame.get("cmd") or "")
        log.info("wecom frame cmd=%s channel=%s", cmd, channel_id)
        if cmd not in ("aibot_msg_callback", "aibot_event_callback"):
            return
        body = frame.get("body") or {}
        self._discover(channel_id, body)

        if cmd != "aibot_msg_callback":
            return
        msgtype = str(body.get("msgtype") or "")
        content = ""
        if msgtype == "text":
            content = str((body.get("text") or {}).get("content") or "").strip()
        from_ = body.get("from") or {}
        user_id = str(from_.get("userid") or "")
        chatid = str(body.get("chatid") or "")
        chattype = str(body.get("chattype") or "")
        target = chatid or user_id

        log_id = ""
        if self.mlog:
            try:
                log_id = self.mlog.record(
                    direction="in",
                    platform="wecom",
                    channel_kind="wecom_aibot",
                    channel_id=channel_id,
                    channel_name=self._channel_name(channel_id),
                    sender=user_id,
                    target=target,
                    body=content or f"[{msgtype or 'event'}]",
                    state="received",
                    detail={"msgtype": msgtype, "chattype": chattype, "cmd": cmd},
                )
            except Exception:
                log.exception("message_log inbound failed")

        if not content:
            log.info("wecom msg empty content, msgtype=%s", msgtype)
            if log_id and self.mlog:
                self.mlog.update_state(log_id, state="ignored", detail={"reason": "not_text"})
            return

        log.info("wecom msg content=%r", content[:80])
        entry = parse_entry(content)
        log.info("wecom msg entry kind=%s", entry.kind)
        if entry.kind == "empty":
            if log_id and self.mlog:
                self.mlog.update_state(log_id, state="ignored", detail={"reason": "empty"})
            return

        group_id = chatid if chattype == "group" else ""
        if not user_id:
            if log_id and self.mlog:
                self.mlog.update_state(log_id, state="failed", error="missing_userid")
            return

        if entry.kind == "unknown":
            reply = error_reply(entry.error, entry.error_hint)
            if log_id and self.mlog:
                self.mlog.update_state(
                    log_id, state="processed", detail={"kind": "error_hint", "reason": entry.error}
                )
            await self._send_reply(channel_id, target, reply, log_id)
            return

        try:
            if entry.kind == "slash":
                reply = await self.dispatch(
                    entry.text,
                    user_id=user_id,
                    group_id=group_id,
                    actor_type="wecom_user",
                    channel="wecom_aibot",
                    channel_id=channel_id,
                )
            else:
                reply = ""
        except Exception as e:
            log.exception("wecom command failed")
            reply = "错误: 内部异常"
            if log_id and self.mlog:
                self.mlog.update_state(
                    log_id,
                    state="failed",
                    error=str(e)[:200],
                    detail={"reason": "processing_failed", "error": str(e)[:200]},
                )
        else:
            if log_id and self.mlog:
                self.mlog.update_state(log_id, state="processed")

        if not reply:
            if log_id and self.mlog:
                self.mlog.update_state(log_id, state="ignored", detail={"reason": "no_reply"})
            return
        await self._send_reply(channel_id, target, reply, log_id)

    async def _send_reply(
        self, channel_id: str, target: str, reply: str, log_id: str
    ) -> None:
        if not target:
            if log_id and self.mlog:
                try:
                    self.mlog.update_state(
                        log_id, detail={"reason": "no_target"}
                    )
                except Exception:
                    pass
            return
        ok = False
        err = ""
        try:
            ok, err = await self.aibot.send_text(channel_id, target, reply)
        except Exception as e:
            err = str(e)[:120]
            log.exception("wecom reply failed")
        if self.mlog:
            try:
                self.mlog.record(
                    direction="out",
                    platform="wecom",
                    channel_kind="wecom_aibot",
                    channel_id=channel_id,
                    channel_name=self._channel_name(channel_id),
                    sender="ayana",
                    target=target,
                    body=reply,
                    state="sent" if ok else ("unknown" if (err or "").startswith("unknown:") else "failed"),
                    error="" if ok else err,
                    reply_to=log_id or "",
                    detail={"kind": "command_reply"},
                )
            except Exception:
                log.exception("message_log reply failed")
        if log_id and self.mlog:
            try:
                reason = "" if ok else ("send_failed" if err else "send_unknown")
                self.mlog.update_state(
                    log_id,
                    replied=ok,
                    detail={
                        "send_ok": ok,
                        "send_err": err[:100] if err else "",
                        **({} if ok else {"reason": reason}),
                    },
                )
            except Exception:
                pass
