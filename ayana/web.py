"""Web console with authenticated reader/admin roles."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from aiohttp import web

from .auth import AuthError, AuthService
from .db import Database, now
from .incidents import IncidentService
from .access import AccessControl as Policy
from .prom import PromClient, summarize_probe

log = logging.getLogger("ayana.web")

SESSION_COOKIE = "ayana_session"


def _host_port(value: str, *, default_port: str = "") -> tuple[str, str]:
    """解析 Host / Origin 的 hostname 与 port（默认端口与 scheme 对齐）。"""
    raw = (value or "").strip()
    if not raw:
        return "", ""
    if "://" in raw:
        try:
            parts = urlsplit(raw)
            port = parts.port
        except ValueError:
            return "", ""
        host = (parts.hostname or "").lower()
        scheme = (parts.scheme or "http").lower()
        if port is None:
            port_s = {"https": "443", "wss": "443", "http": "80", "ws": "80"}.get(scheme, "")
        else:
            port_s = str(port)
        return host, port_s
    # Host 头：可带端口；IPv6 形如 [::1]:6200
    if raw.startswith("["):
        end = raw.find("]")
        host = raw[1:end] if end > 0 else ""
        rest = raw[end + 1 :] if end > 0 else ""
        port = rest[1:] if rest.startswith(":") else ""
        return host.lower(), port or default_port
    if raw.count(":") == 1:
        host, port = raw.split(":", 1)
        return host.lower(), port or default_port
    return raw.lower(), default_port


def _origin_allowed(origin: str, host_hdr: str) -> bool:
    """B3: Origin 必须与 Host 的 hostname[:port] 精确一致，禁止后缀匹配。"""
    if not origin:
        return True
    o_host, o_port = _host_port(origin)
    h_host, h_port = _host_port(host_hdr)
    if not o_host or not h_host:
        return False
    if o_host != h_host:
        return False
    # 端口：均空或相同；scheme 默认端口与 Host 显式默认端口等价
    if o_port and h_port:
        return o_port == h_port
    if o_port and not h_port:
        scheme = (urlsplit(origin).scheme or "http").lower()
        default = {"https": "443", "wss": "443"}.get(scheme, "80")
        return o_port == default
    if h_port and not o_port:
        return h_port in {"80", "443"}
    return True


def _json(data: Any, status: int = 200) -> web.Response:
    return web.json_response(data, status=status)


class WebApp:
    def __init__(
        self,
        db: Database,
        auth: AuthService,
        policy: Policy,
        incidents: IncidentService,
        prom: PromClient,
        *,
        static_dir: Path,
        version: str = "0.2.0",
        webhook_token: str = "",
        alert_ingest=None,
        notifier=None,
        channel_store=None,
        host_monitor=None,
        aibot_manager=None,
        mlog=None,
        promconfig=None,
        nodewatch=None,
        exttx=None,
        alertmanager_webhook_path: str = "/hooks/alertmanager",
    ):
        self.db = db
        self.auth = auth
        self.incidents = incidents
        self.prom = prom
        self.static_dir = static_dir
        self.version = version
        self.webhook_token = webhook_token
        self.alert_ingest = alert_ingest
        self.notifier = notifier
        self.channel_store = channel_store
        self.host_monitor = host_monitor
        self.aibot_manager = aibot_manager
        self.mlog = mlog
        self.promconfig = promconfig
        self.nodewatch = nodewatch
        self.exttx = exttx
        self.alertmanager_webhook_path = alertmanager_webhook_path or "/hooks/alertmanager"

    def build(self) -> web.Application:
        app = web.Application(client_max_size=2_000_000)
        app.router.add_get("/", self.page_index)
        app.router.add_get("/login", self.page_index)

        async def static_with_nocache(request: web.Request) -> web.Response:
            # 静态资源不缓存，避免每次都要无痕/强刷
            name = request.match_info.get("name", "")
            target = (self.static_dir / name).resolve()
            if not str(target).startswith(str(self.static_dir.resolve())) or not target.is_file():
                return web.Response(status=404, text="Not Found")
            resp = web.FileResponse(target)
            resp.headers["Cache-Control"] = "no-cache, must-revalidate"
            resp.headers["Pragma"] = "no-cache"
            return resp

        app.router.add_get("/static/{name}", static_with_nocache)
        app.router.add_get("/static/{name:.+}", static_with_nocache)
        app.router.add_get("/health", self.health)
        app.router.add_get("/ready", self.ready)
        app.router.add_get("/api/me", self.api_me)
        app.router.add_post("/api/login", self.api_login)
        app.router.add_post("/api/login/step", self.api_login_step)
        app.router.add_post("/api/login/totp", self.api_login_totp)
        app.router.add_post("/api/logout", self.api_logout)
        app.router.add_post("/api/totp/setup", self.api_totp_setup)
        app.router.add_post("/api/totp/confirm", self.api_totp_confirm)
        app.router.add_post("/api/totp/disable", self.api_totp_disable)
        app.router.add_post("/api/password", self.api_change_password)
        app.router.add_get("/api/setup/status", self.api_setup_status)
        app.router.add_post("/api/setup/register", self.api_setup_register)
        app.router.add_get("/api/setup/monitor", self.api_setup_monitor_get)
        app.router.add_post("/api/setup/monitor", self.api_setup_monitor_post)
        app.router.add_get("/api/settings/global", self.api_settings_global_get)
        app.router.add_post("/api/settings/global", self.api_settings_global_post)
        app.router.add_get("/api/settings/about", self.api_settings_about)
        app.router.add_post("/api/settings/updates/check", self.api_settings_updates_check)
        app.router.add_get("/api/overview", self.api_overview)
        app.router.add_get("/api/assets", self.api_assets)
        app.router.add_get("/api/assets/{asset_id}", self.api_asset_detail)
        app.router.add_post("/api/assets", self.api_asset_create)
        app.router.add_post("/api/assets/{asset_id}/update", self.api_asset_update)
        app.router.add_delete("/api/assets/{asset_id}", self.api_asset_delete)
        app.router.add_get("/api/incidents", self.api_incidents)
        app.router.add_get("/api/incidents/{inc_id}", self.api_incident_detail)
        app.router.add_post("/api/incidents/{inc_id}/close", self.api_incident_close)
        # 人工 Web 终端（仅登录管理员；Agent 不注册）
        app.router.add_get("/api/audit", self.api_audit)
        app.router.add_get("/api/notifications", self.api_notifications)
        app.router.add_post("/api/notifications/retry", self.api_notifications_retry)
        # 多消息渠道
        app.router.add_get("/api/notify/channels", self.api_notify_channels)
        app.router.add_get("/api/notify/aibot/admins", self.api_notify_aibot_admins)
        app.router.add_post("/api/notify/aibot/admins", self.api_notify_aibot_admins_save)
        app.router.add_get("/api/notify/kinds", self.api_notify_kinds)
        app.router.add_get("/api/notify/platforms", self.api_notify_platforms)
        app.router.add_get("/api/notify/aibot/status", self.api_notify_aibot_status)
        app.router.add_get("/api/notify/aibot/targets", self.api_notify_aibot_targets)
        app.router.add_post("/api/notify/aibot/targets", self.api_notify_aibot_targets_save)
        app.router.add_get("/api/messages", self.api_messages)
        app.router.add_get("/api/messages/{mid}", self.api_message_detail)
        app.router.add_post("/api/notify/channels", self.api_notify_channel_create)
        app.router.add_post("/api/notify/channels/update", self.api_notify_channel_update)
        app.router.add_post("/api/notify/channels/delete", self.api_notify_channel_delete)
        app.router.add_post("/api/notify/channels/enabled", self.api_notify_channel_enabled)
        app.router.add_post("/api/notify/channels/test", self.api_notify_channel_test)
        app.router.add_get("/api/notify/outbox", self.api_notify_outbox)
        app.router.add_post("/api/node-watch/heartbeat", self.api_node_watch_heartbeat)
        app.router.add_get("/api/node-watch/status", self.api_node_watch_status)
        app.router.add_post("/api/node-watch/send-test", self.api_node_watch_send_test)
        app.router.add_post("/api/node-watch/invite/generate", self.api_node_watch_invite_generate)
        app.router.add_post("/api/node-watch/invite/parse", self.api_node_watch_invite_parse)
        app.router.add_post("/api/node-watch/invite/apply", self.api_node_watch_invite_apply)
        app.router.add_post("/api/node-watch/settings", self.api_node_watch_settings)
        # 主机资源监控
        app.router.add_get("/api/monitor/hosts", self.api_monitor_hosts)
        app.router.add_get("/api/monitor/host/{asset_id}", self.api_monitor_host)
        app.router.add_get("/api/monitor/business/{asset_id}", self.api_monitor_business)
        # 面板
        app.router.add_get("/api/dashboard/panels", self.api_dashboard_list)
        app.router.add_post("/api/dashboard/panels", self.api_dashboard_save)
        app.router.add_delete("/api/dashboard/panels/{pid}", self.api_dashboard_remove)
        app.router.add_post("/api/dashboard/preview", self.api_dashboard_preview)
        app.router.add_get("/api/prom/probe", self.api_prom_probe)
        app.router.add_get("/api/promconfig/overview", self.api_promconfig_overview)
        app.router.add_get("/api/promconfig/config", self.api_promconfig_config)
        app.router.add_get("/api/promconfig/targets", self.api_promconfig_targets)
        app.router.add_post("/api/promconfig/targets", self.api_promconfig_target_add)
        app.router.add_post("/api/promconfig/targets/update", self.api_promconfig_target_update)
        app.router.add_post("/api/promconfig/targets/delete", self.api_promconfig_target_delete)
        app.router.add_post("/api/promconfig/jobs/delete", self.api_promconfig_job_delete)
        app.router.add_get("/api/promconfig/rules", self.api_promconfig_rules)
        app.router.add_get("/api/promconfig/rules/templates", self.api_promconfig_rule_templates)
        app.router.add_post("/api/promconfig/rules/template", self.api_promconfig_rule_apply_template)
        app.router.add_post("/api/promconfig/rules/update", self.api_promconfig_rule_update)
        app.router.add_post("/api/promconfig/validate", self.api_promconfig_validate)
        app.router.add_post("/api/promconfig/rollback", self.api_promconfig_rollback)
        app.router.add_post(self.alertmanager_webhook_path, self.hook_alertmanager)
        # 外部事务
        app.router.add_post("/api/ext/report", self.api_ext_report)
        app.router.add_get("/api/ext/transactions", self.api_ext_transactions)
        app.router.add_post("/api/ext/transactions", self.api_ext_transaction_create)
        app.router.add_post("/api/ext/transactions/{tid}/update", self.api_ext_transaction_update)
        app.router.add_post("/api/ext/transactions/{tid}/enabled", self.api_ext_transaction_enabled)
        app.router.add_delete("/api/ext/transactions/{tid}", self.api_ext_transaction_delete)
        app.router.add_post("/api/ext/transactions/{tid}/tokens", self.api_ext_token_issue)
        app.router.add_post("/api/ext/transactions/{tid}/rotate", self.api_ext_token_rotate)
        app.router.add_post("/api/ext/tokens/{token_id}/revoke", self.api_ext_token_revoke)
        app.router.add_get("/api/ext/transactions/{tid}/runs", self.api_ext_runs)
        return app

    # ---- auth helpers ----

    def _session(self, request: web.Request) -> dict[str, Any] | None:
        cookies = getattr(request, "cookies", None) or {}
        sid = cookies.get(SESSION_COOKIE, "")
        headers = getattr(request, "headers", None) or {}
        return self.auth.get_session(
            sid,
            ip=getattr(request, "remote", "") or "",
            ua=headers.get("User-Agent", "") if hasattr(headers, "get") else "",
        )

    def _require_auth(self, request: web.Request) -> dict[str, Any] | None:
        sess = self._session(request)
        if not sess:
            raise web.HTTPUnauthorized(text=json.dumps({"error": "unauthorized"}))
        self._enforce_password_change(request, sess)
        return sess

    def _enforce_password_change(self, request: web.Request, sess: dict) -> None:
        """首登强制改密：仅放行 me/logout/password 与首登监控配置。"""
        if not sess.get("must_change_password"):
            return
        path = request.rel_url.path
        if path in ("/api/me", "/api/logout", "/api/password", "/api/setup/monitor"):
            return
        raise web.HTTPForbidden(
            text=json.dumps({
                "error": "password_change_required",
                "message": "首次登录或口令已重置，请先修改密码。",
            })
        )

    def _require_admin(self, request: web.Request) -> dict[str, Any]:
        sess = self._require_auth(request)
        if not sess.get("is_admin"):
            raise web.HTTPForbidden(text=json.dumps({"error": "admin_required"}))
        return sess

    def _check_csrf(self, request: web.Request, sess: dict) -> None:
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return
        origin = request.headers.get("Origin", "")
        host = request.headers.get("Host", "")
        # 允许同源或无 Origin（curl）；非法 Origin 直接拒绝
        if origin and host and not _origin_allowed(origin, host):
            raise web.HTTPForbidden(text=json.dumps({"error": "bad_origin"}))
        token = request.headers.get("X-CSRF-Token", "") or (
            request.rel_url.query.get("csrf", "")
        )
        if not token or not hmac.compare_digest(token, sess.get("csrf_token", "")):
            raise web.HTTPForbidden(text=json.dumps({"error": "bad_csrf"}))

    # ---- pages ----

    async def page_index(self, request: web.Request) -> web.Response:
        index = self.static_dir / "index.html"
        if index.exists():
            resp = web.FileResponse(index)
            resp.headers["Cache-Control"] = "no-cache, must-revalidate"
            return resp
        return web.Response(text="Ayana", content_type="text/plain")

    async def health(self, request: web.Request) -> web.Response:
        """进程活着。不因外部依赖不可用而 503。"""
        return _json(
            {
                "ok": True,
                "service": "ayana",
                "version": self.version,
                "uptime_ok": True,
            }
        )

    async def ready(self, request: web.Request) -> web.Response:
        """是否具备可信处理工作的条件。

        - 未登录：仅返回 ok/version（A2：不暴露 Worker/积压/依赖细节）
        - 已登录：DB / schema 必须可用，否则 503；外部依赖降级展示
        """
        sess = self._session(request)
        if not sess:
            try:
                self.db.query_one("SELECT 1 AS x")
                ver = self.db.schema_version()
                from .db import SCHEMA_VERSION

                ok = ver == SCHEMA_VERSION
            except Exception:
                ok = False
            return _json(
                {"ok": ok, "version": self.version, "detail": "auth_required"},
                200 if ok else 503,
            )

        checks: dict[str, Any] = {}
        reasons: list[str] = []

        # DB
        try:
            self.db.query_one("SELECT 1 AS x")
            checks["db"] = "available"
        except Exception as e:
            checks["db"] = f"unavailable:{e}"
            reasons.append("db")

        # schema
        try:
            ver = self.db.schema_version()
            from .db import SCHEMA_VERSION

            checks["schema"] = "current" if ver == SCHEMA_VERSION else f"mismatch:{ver}"
            if ver != SCHEMA_VERSION:
                reasons.append("schema")
        except Exception as e:
            checks["schema"] = f"error:{e}"
            reasons.append("schema")

        # outbox backlog
        try:
            n = self.db.query_one(
                "SELECT COUNT(*) AS n FROM notification_outbox"
                " WHERE state IN ('pending','retry')"
            )
            checks["outbox_backlog"] = int(n["n"] if n else 0)
        except Exception:
            checks["outbox_backlog"] = -1

        # worker 心跳（main 后台任务写入 meta）
        for key, label in (
            ("worker_outbox_last_ok", "outbox"),
            ("worker_reconcile_last_ok", "reconcile"),
            ("worker_agent_last_ok", "agent"),
        ):
            try:
                row = self.db.query_one("SELECT value FROM meta WHERE key=?", (key,))
                last = float(row["value"]) if row and row["value"] else 0.0
                age = time.time() - last if last else -1
                checks[f"{label}_age_sec"] = round(age, 1) if age >= 0 else None
                checks[label] = "ok" if 0 <= age < 300 else ("stale" if last else "unknown")
                if last and age > 600:
                    checks[label] = "dead"
                    reasons.append(label)
            except Exception:
                checks[label] = "unknown"

        # 外部依赖：degraded 不阻塞 ready
        try:
            from .db import SCHEMA_VERSION as _sv

            checks["prometheus"] = getattr(self.prom, "last_status", "unknown")
            checks["alertmanager"] = getattr(self.alert_ingest, "last_status", "unknown")
        except Exception:
            pass

        ok = not reasons
        return _json(
            {
                "ok": ok,
                "version": self.version,
                "checks": checks,
                "reasons": reasons,
                "note": "外部依赖降级不影响 ready；DB/schema 不可用则 not ready",
            },
            200 if ok else 503,
        )

    # ---- auth api ----

    async def api_me(self, request: web.Request) -> web.Response:
        sess = self._session(request)
        if not sess:
            return _json({"ok": False, "user": None})
        return _json(
            {
                "ok": True,
                "user": {
                    "username": sess["username"],
                    "is_admin": sess["is_admin"],
                    "user_id": sess["user_id"],
                    "must_change_password": bool(sess.get("must_change_password")),
                    "totp_enabled": bool(self.auth.totp_enabled(sess["username"])),
                },
                "csrf_token": sess["csrf_token"],
            }
        )

    async def api_login_step(self, request: web.Request) -> web.Response:
        """两阶段登录第一步：密码。未 2FA 直接建会话；2FA 返回 need_totp。"""
        try:
            body = await request.json()
        except Exception:
            return _json({"ok": False, "error": "bad_json"}, 400)
        if not isinstance(body, dict):
            return _json({"ok": False, "error": "bad_json"}, 400)
        ip = request.remote or ""
        ua = request.headers.get("User-Agent", "")
        try:
            res = self.auth.begin_login(
                body.get("username", ""), body.get("password", ""), ip=ip, ua=ua
            )
        except AuthError as e:
            return _json({"ok": False, "error": e.code, "message": str(e)}, 401)
        if res.get("complete"):
            sess = res["session"]
            resp = _json({"ok": True, "complete": True, "csrf_token": sess["csrf_token"]})
            resp.set_cookie(
                SESSION_COOKIE,
                sess["session_id"],
                httponly=True,
                samesite="Lax",
                max_age=self.auth.session_ttl,
                path="/",
            )
            self.db.audit("web_user", body.get("username", ""), "login_ok", detail={"ip": ip})
            return resp
        return _json(
            {
                "ok": True,
                "complete": False,
                "need_totp": True,
                "pending_id": res.get("pending_id", ""),
                "username": res.get("username", ""),
            }
        )

    async def api_login_totp(self, request: web.Request) -> web.Response:
        """两阶段登录第二步：TOTP / 恢复码。通过后才建完整会话。"""
        try:
            body = await request.json()
        except Exception:
            return _json({"ok": False, "error": "bad_json"}, 400)
        if not isinstance(body, dict):
            return _json({"ok": False, "error": "bad_json"}, 400)
        ip = request.remote or ""
        ua = request.headers.get("User-Agent", "")
        try:
            sess = self.auth.complete_login(
                body.get("pending_id", ""),
                totp_code=body.get("totp", "") or body.get("code", ""),
                recovery_code=body.get("recovery_code", ""),
                ip=ip,
                ua=ua,
            )
        except AuthError as e:
            return _json({"ok": False, "error": e.code, "message": str(e)}, 401)
        resp = _json({"ok": True, "complete": True, "csrf_token": sess["csrf_token"]})
        resp.set_cookie(
            SESSION_COOKIE,
            sess["session_id"],
            httponly=True,
            samesite="Lax",
            max_age=self.auth.session_ttl,
            path="/",
        )
        self.db.audit("web_user", "", "login_ok", detail={"ip": ip, "stage": "totp"})
        return resp

    async def api_login(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return _json({"ok": False, "error": "bad_json"}, 400)
        if not isinstance(body, dict):
            return _json({"ok": False, "error": "bad_json"}, 400)
        ip = request.remote or ""
        ua = request.headers.get("User-Agent", "")
        try:
            sess = self.auth.login(
                body.get("username", ""),
                body.get("password", ""),
                body.get("totp", ""),
                body.get("recovery_code", ""),
                ip=ip,
                ua=ua,
            )
        except AuthError as e:
            return _json({"ok": False, "error": e.code, "message": str(e)}, 401)
        resp = _json({"ok": True, "csrf_token": sess["csrf_token"]})
        resp.set_cookie(
            SESSION_COOKIE,
            sess["session_id"],
            httponly=True,
            samesite="Lax",
            max_age=self.auth.session_ttl,
            path="/",
        )
        self.db.audit("web_user", body.get("username", ""), "login_ok", detail={"ip": ip})
        return resp

    async def api_logout(self, request: web.Request) -> web.Response:
        sess = self._session(request)
        if sess:
            # A3: 已登录会话的注销需 CSRF，防跨站强制登出
            self._check_csrf(request, sess)
            self.auth.logout(sess["session_id"])
        resp = _json({"ok": True})
        resp.del_cookie(SESSION_COOKIE)
        return resp

    async def api_totp_setup(self, request: web.Request) -> web.Response:
        sess = self._require_auth(request)
        self._check_csrf(request, sess)
        body = await request.json()
        try:
            data = self.auth.setup_totp(
                sess["user_id"], password=body.get("password", ""), totp_code=body.get("totp", "")
            )
        except AuthError as e:
            return _json({"ok": False, "error": e.code, "message": str(e)}, 400)
        return _json({"ok": True, **data})

    async def api_totp_confirm(self, request: web.Request) -> web.Response:
        sess = self._require_auth(request)
        self._check_csrf(request, sess)
        body = await request.json()
        try:
            codes = self.auth.confirm_totp(
                sess["user_id"], body.get("code", ""), password=body.get("password", "")
            )
        except AuthError as e:
            return _json({"ok": False, "error": e.code, "message": str(e)}, 400)
        # 旧会话已被撤销，给当前会话重新签发
        new_sess = self.auth._issue_session(
            sess["user_id"],
            request.remote or "",
            request.headers.get("User-Agent", ""),
        )
        self.db.audit("web_user", sess["username"], "totp_enabled")
        resp = _json({"ok": True, "recovery_codes": codes, "csrf_token": new_sess["csrf_token"]})
        resp.set_cookie(
            SESSION_COOKIE,
            new_sess["session_id"],
            httponly=True,
            samesite="Lax",
            max_age=self.auth.session_ttl,
            path="/",
        )
        return resp

    async def api_totp_disable(self, request: web.Request) -> web.Response:
        sess = self._require_auth(request)
        self._check_csrf(request, sess)
        body = await request.json()
        try:
            self.auth.disable_totp(
                sess["user_id"], password=body.get("password", ""), totp_code=body.get("totp", "")
            )
        except AuthError as e:
            return _json({"ok": False, "error": e.code, "message": str(e)}, 400)
        new_sess = self.auth._issue_session(
            sess["user_id"],
            request.remote or "",
            request.headers.get("User-Agent", ""),
        )
        resp = _json({"ok": True, "csrf_token": new_sess["csrf_token"]})
        resp.set_cookie(
            SESSION_COOKIE,
            new_sess["session_id"],
            httponly=True,
            samesite="Lax",
            max_age=self.auth.session_ttl,
            path="/",
        )
        return resp

    async def api_change_password(self, request: web.Request) -> web.Response:
        sess = self._require_auth(request)
        self._check_csrf(request, sess)
        try:
            body = await request.json()
        except Exception:
            return _json({"ok": False, "error": "bad_json", "message": "请求体不是合法 JSON"}, 400)
        if not isinstance(body, dict):
            return _json({"ok": False, "error": "bad_json", "message": "请求体不是合法 JSON"}, 400)

        old_password = body.get("old_password", "")
        new_password = body.get("new_password", "")
        confirm_password = body.get("confirm_password", "")
        if isinstance(confirm_password, str) and confirm_password != "" and confirm_password != new_password:
            return _json(
                {"ok": False, "error": "mismatch", "message": "两次输入的新密码不一致"},
                400,
            )

        must = bool(sess.get("must_change_password"))
        try:
            # 首登/强制改密：不要求旧密，保留当前会话；主动改密：验旧密并撤销全部会话
            self.auth.change_password(
                sess["user_id"],
                old_password if isinstance(old_password, str) else "",
                new_password if isinstance(new_password, str) else "",
                require_old=not must,
                keep_session_id=sess.get("session_id") if must else None,
            )
        except AuthError as e:
            return _json({"ok": False, "error": e.code, "message": str(e)}, 400)
        self.db.audit(
            "web_user",
            sess["username"],
            "password_changed",
            detail={"forced": must},
        )
        return _json({"ok": True, "must_change_password": False, "session_kept": bool(must)})

    # ---- first-run setup token registration ----

    def _setup_token_hint(self) -> str:
        """告诉用户去哪里看 token 文件，不暴露 token 本身。"""
        try:
            from pathlib import Path as _P

            db_path = _P(self.db.path).resolve()
            return str(db_path.parent / "setup-admin.token")
        except Exception:
            return "与数据库同目录的 setup-admin.token"

    async def api_setup_status(self, request: web.Request) -> web.Response:
        """公开：是否可注册。仅 pending 且服务端状态明确时才 true。"""
        sess = self._session(request)
        if sess:
            return _json(
                {
                    "ok": True,
                    "setup_required": bool(sess.get("must_change_password")),
                    "register_open": False,
                    "state": self.auth.setup_state() if self.auth else "unknown",
                    "logged_in": True,
                }
            )
        state = self.auth.setup_state() if self.auth else "unknown"
        n = self.auth.user_count() if self.auth else 0
        # 双重条件：显式 pending + 空用户；缺一不可
        register_open = state == "pending" and n == 0
        return _json(
            {
                "ok": True,
                "setup_required": False,
                "register_open": register_open,
                "state": state,
                "logged_in": False,
                "token_hint": self._setup_token_hint() if register_open else "",
            }
        )

    async def api_setup_register(self, request: web.Request) -> web.Response:
        """Token 一次性注册管理员。无会话可访问；成功即建会话。"""
        try:
            body = await request.json()
        except Exception:
            return _json({"ok": False, "error": "bad_json", "message": "请求体不是合法 JSON"}, 400)
        if not isinstance(body, dict):
            return _json({"ok": False, "error": "bad_json", "message": "请求体不是合法 JSON"}, 400)
        token = body.get("token", "")
        username = body.get("username", "")
        password = body.get("password", "")
        confirm = body.get("confirm_password", "")
        if isinstance(confirm, str) and confirm and confirm != password:
            return _json(
                {"ok": False, "error": "mismatch", "message": "两次输入的密码不一致"},
                400,
            )
        ip = request.remote or ""
        ua = request.headers.get("User-Agent", "")
        try:
            sess = self.auth.register_admin(
                token if isinstance(token, str) else "",
                username if isinstance(username, str) else "",
                password if isinstance(password, str) else "",
                ip=ip,
                ua=ua,
            )
        except AuthError as e:
            return _json({"ok": False, "error": e.code, "message": str(e)}, 400)
        self.db.audit(
            "web_user",
            str(username),
            "admin_registered",
            detail={"ip": ip, "method": "setup_token"},
        )
        resp = _json(
            {
                "ok": True,
                "csrf_token": sess["csrf_token"],
                "user": {"username": str(username), "is_admin": True, "must_change_password": False},
            }
        )
        resp.set_cookie(
            SESSION_COOKIE,
            sess["session_id"],
            httponly=True,
            samesite="Lax",
            max_age=self.auth.session_ttl,
            path="/",
        )
        return resp

    # ---- monitoring setup (resource page; not on first-login) ----

    async def api_setup_monitor_get(self, request: web.Request) -> web.Response:
        sess = self._require_auth(request)
        prom_url = self._meta_get("prometheus_url") or getattr(self.prom, "base_url", "")
        am_url = self._meta_get("alertmanager_url") or str(
            (getattr(self, "cfg", None) or {}).get("alertmanager_url") or ""
        )
        if not hasattr(self, "cfg"):
            am_url = self._meta_get("alertmanager_url")
        prom_ok, prom_err = await self._probe_prometheus()
        return _json(
            {
                "ok": True,
                "prometheus_url": prom_url,
                "alertmanager_url": am_url,
                "prometheus_ok": prom_ok,
                "prometheus_error": prom_err,
                "prometheus_hint": (
                    ""
                    if prom_ok
                    else "未检测到可用的 Prometheus，请先安装并启动 Prometheus（或把 prometheus_url 指向已有实例）。"
                ),
                "is_admin": bool(sess.get("is_admin")),
            }
        )

    async def _probe_prometheus(self) -> tuple[bool, str]:
        """轻量探测 Prometheus 是否可用（供一键接入前置检查）。"""
        if not getattr(self, "prom", None):
            return False, "prom_client_missing"
        try:
            await self.prom.query("1")
            return True, ""
        except Exception as error:
            log.warning("Prometheus settings probe failed: %s", type(error).__name__)
            return False, "连接失败，请检查监控地址和服务状态后重试。"

    def _mask_secret(self, value: str) -> str:
        v = (value or "").strip()
        if not v:
            return ""
        if len(v) <= 8:
            return "****"
        return v[:4] + "****" + v[-2:]

    async def api_settings_global_get(self, request: web.Request) -> web.Response:
        sess = self._require_admin(request)
        prom_url = self._meta_get("prometheus_url") or getattr(self.prom, "base_url", "")
        am_url = self._meta_get("alertmanager_url")
        prom_ok, prom_err = await self._probe_prometheus()
        return _json(
            {
                "ok": True,
                "prometheus_url": prom_url,
                "alertmanager_url": am_url,
                "prometheus_ok": prom_ok,
                "prometheus_error": prom_err,
            }
        )

    async def api_settings_global_post(self, request: web.Request) -> web.Response:
        """全局设置：Prometheus / Alertmanager。仅管理员。"""
        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        try:
            body = await request.json()
        except Exception:
            return _json({"ok": False, "error": "bad_json", "message": "请求体不是合法 JSON"}, 400)
        if not isinstance(body, dict):
            return _json({"ok": False, "error": "bad_json", "message": "请求体不是合法 JSON"}, 400)

        prom_url = str(body.get("prometheus_url") or "").strip()
        am_url = str(body.get("alertmanager_url") or "").strip()

        for label, url in (("prometheus_url", prom_url), ("alertmanager_url", am_url)):
            if url and not re.fullmatch(r"https?://[^\s]+", url):
                return _json(
                    {"ok": False, "error": "bad_url", "message": f"{label} 必须是 http(s) 地址"},
                    400,
                )
        if prom_url:
            self._meta_set("prometheus_url", prom_url.rstrip("/"))
            if getattr(self, "prom", None):
                self.prom.base_url = prom_url.rstrip("/")
                self.prom._fail_streak = 0
                self.prom._open_until = 0.0
        if am_url:
            self._meta_set("alertmanager_url", am_url.rstrip("/"))

        self.db.audit(
            "web_user",
            sess["username"],
            "settings_global_updated",
            detail={
                "prometheus_url": bool(prom_url),
                "alertmanager_url": bool(am_url),
            },
        )
        prom_ok, prom_err = await self._probe_prometheus()
        return _json(
            {
                "ok": True,
                "prometheus_url": getattr(self.prom, "base_url", "") if self.prom else "",
                "alertmanager_url": am_url or self._meta_get("alertmanager_url"),
                "prometheus_ok": prom_ok,
                "prometheus_error": prom_err,
            }
        )

    async def api_setup_monitor_post(self, request: web.Request) -> web.Response:
        """首次登录/独立部署：配置监控接入地址。写 DB meta 并立即生效。"""
        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        try:
            body = await request.json()
        except Exception:
            return _json({"ok": False, "error": "bad_json", "message": "请求体不是合法 JSON"}, 400)
        if not isinstance(body, dict):
            return _json({"ok": False, "error": "bad_json", "message": "请求体不是合法 JSON"}, 400)

        prom_url = str(body.get("prometheus_url") or "").strip()
        am_url = str(body.get("alertmanager_url") or "").strip()
        for label, url in (("prometheus_url", prom_url), ("alertmanager_url", am_url)):
            if not url:
                continue
            if not re.fullmatch(r"https?://[^\s]+", url):
                return _json(
                    {"ok": False, "error": "bad_url", "message": f"{label} 必须是 http(s) 地址"},
                    400,
                )
            if len(url) > 300:
                return _json(
                    {"ok": False, "error": "bad_url", "message": f"{label} 过长"},
                    400,
                )

        if prom_url:
            self._meta_set("prometheus_url", prom_url.rstrip("/"))
            if getattr(self, "prom", None):
                self.prom.base_url = prom_url.rstrip("/")
                # 换地址后重置熔断，便于立即探测
                self.prom._fail_streak = 0
                self.prom._open_until = 0.0
        if am_url:
            self._meta_set("alertmanager_url", am_url.rstrip("/"))

        probe = {"ok": None, "error": ""}
        if prom_url and getattr(self, "prom", None):
            try:
                await self.prom.query("1")
                probe = {"ok": True, "error": ""}
            except Exception as error:
                log.warning("Prometheus setup probe failed: %s", type(error).__name__)
                probe = {"ok": False, "error": "连接失败，请检查监控地址和服务状态后重试。"}

        self.db.audit(
            "web_user",
            sess["username"],
            "monitor_setup",
            detail={"prometheus_url": prom_url or "", "probe_ok": probe.get("ok")},
        )
        return _json(
            {
                "ok": True,
                "prometheus_url": prom_url or getattr(self.prom, "base_url", ""),
                "alertmanager_url": am_url,
                "probe": probe,
            }
        )

    # ---- Unified settings center: versioned prompts, inventory and about ----

    async def _settings_body(self, request: web.Request, allowed: set[str]) -> dict | None:
        try:
            body = await request.json()
        except (ValueError, TypeError):
            return None
        return body if isinstance(body, dict) and not set(body) - allowed else None

    @staticmethod
    def _settings_failure(error: Exception) -> web.Response:
        messages = {
            "invalid_prompt_key": "请选择有效的提示词。",
            "empty_prompt": "提示词不能为空。",
            "prompt_too_long": "提示词不能超过 20000 个字符。",
            "invalid_prompt": "提示词包含无效字符。",
            "invalid_change_note": "变更说明不能超过 300 个字符。",
            "invalid_version_id": "请选择有效的历史版本。",
            "version_not_found": "该提示词版本不存在。",
        }
        code = str(error) if isinstance(error, ValueError) else "settings_failed"
        if code not in messages:
            code = "settings_failed"
        return _json({"ok": False, "error": code, "message": messages.get(code, "设置操作未完成，请稍后重试。")}, 400 if code in messages else 500)

    async def api_settings_about(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        from .settings_admin import PROJECT_URL
        return _json({"ok": True, "ayana_version": self.version,
                      "project_url": PROJECT_URL, "update_supported": True,
                      "update_note": "检查项目正式发布版本，不会安装或执行更新。"})

    async def api_settings_updates_check(self, request: web.Request) -> web.Response:
        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        body = await self._settings_body(request, set())
        if body is None:
            return _json({"ok": False, "error": "bad_request", "message": "请求格式不正确。"}, 400)
        from .settings_admin import check_update
        result = await check_update(self.version)
        self.db.audit("web_user", sess["username"], "settings_update_checked", detail={"result": result.get("result") or result.get("error")}, channel="web")
        return _json(result)

    # ---- business api ----

    async def api_overview(self, request: web.Request) -> web.Response:
        sess = self._require_auth(request)
        from .business import host_health_view

        # 短缓存：避免前端连点/轮询把 Prom 探测打满（Windows 连接拒绝约 2s/次）
        now_ts = time.time()
        visible = self._visible_asset_ids(sess)
        cache = getattr(self, "_overview_cache", None)
        if cache and cache.get("visible") == visible and (now_ts - cache["at"]) < 5.0:
            return _json(cache["data"])

        assets_raw = [row for row in self.db.query("SELECT * FROM assets ORDER BY id") if row["id"] in visible]
        open_inc = [incident for incident in self.incidents.list_incidents(status="open", limit=50) if incident.get("asset_id") in visible]
        open_by_asset = {}
        for i in open_inc:
            aid = i.get("asset_id") or ""
            open_by_asset[aid] = open_by_asset.get(aid, 0) + 1

        # Share the actual samples/selectors with resources.
        results = await asyncio.gather(*(self._prom_business_items(dict(asset)) for asset in assets_raw))
        business_map = {asset["id"]: result[0] for asset, result in zip(assets_raw, results)}
        host_status = await self.host_monitor.hosts_status([dict(asset) for asset in assets_raw]) if self.host_monitor else []
        host_map = {item["asset_id"]: item for item in host_status}
        firing_by_asset = self._monitor_firing()

        assets = []
        for a in assets_raw:
            d = dict(a)
            d["objects"] = [
                dict(o)
                for o in self.db.query("SELECT * FROM objects WHERE asset_id=?", (a["id"],))
            ]
            prom_items = business_map.get(a["id"], [])
            metric = host_map.get(a["id"], {})
            view = host_health_view(
                prom_items=prom_items,
                metric_state=metric.get("state", ""),
                metric_error=metric.get("error", ""),
                firing_severities=firing_by_asset.get(a["id"], []),
            )
            d["health"] = view["health"]
            d["health_dot"] = view["health_dot"]
            d["business_summary"] = view["business_summary"]
            d["probe"] = {"state": view["health"].get("state", "unknown")}
            assets.append(d)
        need = [i for i in open_inc if i.get("need_human")]
        sources = {}
        try:
            targets = await self.prom.targets()
            sources["prometheus_targets"] = len(targets)
            sources["prometheus_unhealthy"] = sum(1 for t in targets if t.get("health") != "up")
        except Exception as e:
            sources["prometheus_error"] = str(e)[:200]

        # 系统健康度：唯一分数 + MAGI 分项拆解（真实数据）
        from .health import HOST_OBSERVED_STATES, system_health_ratio

        # 业务检查项（探测 / required / MySQL）归「业务检查」，与底部「业务检查」同一集合；
        # 「主机状态采集」只统计主机行（8 台就是 8/8）。
        check_items = [{"state": item["state"], "object": item["name"], "asset": aid}
                       for aid, items in business_map.items() for item in items]

        # 主机基础资源（node 指标层）归「主机状态采集」
        host_items = [
            {"state": item.get("state") or "", "object": item.get("display_name") or item.get("asset_id") or "",
             "asset": item.get("asset_id") or ""}
            for item in host_status
        ]

        # 告警状态：单项状态（当前有 firing → 0/1；无 → 1/1）
        # 不把每条历史未结案事件算进来；只反映「此刻告警面是否干净」
        alert_items: list[dict] = []
        try:
            n_firing = sum(1 for row in self.db.query(
                "SELECT asset_id FROM alert_episodes WHERE status='firing'"
                " AND (source_state IS NULL OR source_state='firing')"
            ) if row["asset_id"] in visible)
            # Absence of alerts is not a successful observation.
            # 已观测的主机采集或业务检查同样构成观测依据。
            if n_firing or check_items or any(
                (h.get("state") or "").lower() in HOST_OBSERVED_STATES for h in host_items
            ):
                alert_items.append({"state": "unhealthy" if n_firing else "healthy"})
        except Exception:
            pass

        health_ratio = system_health_ratio(
            check_items=check_items,
            host_items=host_items,
            alert_items=alert_items,
        )
        quiet = not need and not open_inc
        data = {
            "ok": True,
            "version": self.version,
            "assets": assets,
            "open_incidents": open_inc,
            "need_human": need,
            "sources": sources,
            "health_ratio": health_ratio,
            "quiet": quiet,
            "node_watch": self.nodewatch.overview_summary() if self.nodewatch else {"level": "off", "peers": []},
        }
        self._overview_cache = {"at": time.time(), "visible": visible, "data": data}
        return _json(data)

    def _visible_asset_ids(self, sess: dict) -> set[str]:
        """Authenticated console users may read inventory; mutations require admin."""
        if not sess or not sess.get("username"):
            return set()
        return {r["id"] for r in self.db.query("SELECT id FROM assets")}

    @staticmethod
    def _monitor_not_onboarded(overview: dict) -> bool:
        """监控未接入：连接失败/无样本，而不是采集器装好后故障。"""
        state = (overview or {}).get("state") or ""
        if state in ("no_data", "not_configured"):
            return True
        return False

    def _meta_get(self, key: str) -> str:
        row = self.db.query_one("SELECT value FROM meta WHERE key=?", (key,))
        return str(row["value"]) if row and row["value"] is not None else ""

    def _meta_set(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    def _asset_monitor_host(self, asset: dict) -> str:
        """解析监控地址：monitor_host 优先，其次 host。"""
        for key in ("monitor_host", "host"):
            host = str(asset.get(key) or "").strip()
            if host:
                return host
        return ""

    async def api_assets(self, request: web.Request) -> web.Response:
        sess = self._require_auth(request)
        visible = self._visible_asset_ids(sess)
        rows = self.db.query("SELECT * FROM assets ORDER BY id")
        out = []
        for r in rows:
            # S10: 只返回调用者有权看到的资产
            if r["id"] not in visible:
                continue
            d = dict(r)
            d["objects"] = [
                dict(o)
                for o in self.db.query("SELECT * FROM objects WHERE asset_id=?", (r["id"],))
            ]
            host = self._asset_monitor_host(d)
            d["host"] = host
            d["monitor_host"] = host
            out.append(d)
        return _json({"ok": True, "assets": out})

    def _asset_payload(self, body: dict) -> dict:
        aid = str(body.get("id") or "").strip()
        if not aid or not aid.replace("_", "").replace("-", "").isalnum() or len(aid) > 32:
            raise ValueError("bad_asset_id")
        return {
            "id": aid.lower(),
            "display_name": str(body.get("display_name") or aid).strip(),
            "host": str(body.get("host") or "").strip(),
            "prom_asset": str(body.get("prom_asset") or aid).strip(),
            "notes": str(body.get("notes") or "").strip(),
        }

    async def api_asset_create(self, request: web.Request) -> web.Response:
        """添加主机：创建资产（read/write 别名供机器人查询命令使用）。"""
        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        body = await request.json()
        try:
            p = self._asset_payload(body)
        except Exception as e:
            return _json({"ok": False, "error": str(e)}, 400)
        existing = self.db.query_one("SELECT id FROM assets WHERE id=?", (p["id"],))
        if existing:
            return _json({"ok": False, "error": "asset_exists"}, 409)
        t = now()
        # 别名约定：asset / asset-exec
        read_alias = p["id"]
        write_alias = f"{p['id']}-exec"
        with self.db.tx() as conn:
            conn.execute(
                "INSERT INTO assets(id, display_name, read_alias, write_alias, expected_host_id,"
                " prom_asset, host, enabled, notes, created_at, updated_at)"
                " VALUES(?,?,?,?,? ,?,?,1,?,?,?)",
                (
                    p["id"], p["display_name"], read_alias, write_alias, "",
                    p["prom_asset"], p["host"], p["notes"], t, t,
                ),
            )
            conn.execute(
                "INSERT INTO audit_log(at, actor_type, actor_id, entry, asset_id, detail_json, channel)"
                " VALUES(?,?,?,?,?,?,?)",
                (
                    t, "web_user", sess["username"], "asset_created", p["id"],
                    __import__("json").dumps({"host": p["host"]}, ensure_ascii=False),
                    "web",
                ),
            )
        return _json({"ok": True, "asset_id": p["id"]})

    async def api_asset_update(self, request: web.Request) -> web.Response:
        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        aid = request.match_info["asset_id"]
        body = await request.json()
        row = self.db.query_one("SELECT * FROM assets WHERE id=?", (aid,))
        if not row:
            return _json({"ok": False, "error": "not_found"}, 404)
        t = now()
        display = str(body.get("display_name") or row["display_name"]).strip()
        notes = str(body.get("notes") or row["notes"]).strip()
        host = str(body.get("host") if "host" in body else row["host"] or "").strip()
        enabled = row["enabled"]
        if "enabled" in body:
            enabled = 1 if body.get("enabled") else 0
        self.db.execute(
            "UPDATE assets SET display_name=?, notes=?, host=?, enabled=?, updated_at=? WHERE id=?",
            (display, notes, host, enabled, t, aid),
        )
        self.db.audit(
            "web_user", sess["username"], "asset_updated",
            asset_id=aid,
            detail={"display_name": display, "enabled": enabled},
            channel="web",
        )
        return _json({"ok": True, "asset_id": aid})

    async def api_asset_delete(self, request: web.Request) -> web.Response:
        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        aid = request.match_info["asset_id"]
        row = self.db.query_one("SELECT * FROM assets WHERE id=?", (aid,))
        if not row:
            return _json({"ok": False, "error": "not_found"}, 404)
        # 有未关闭事件时拒绝删除
        busy = self.db.query_one(
            "SELECT COUNT(*) AS n FROM incidents WHERE asset_id=? AND status='open'",
            (aid,),
        )
        if busy and busy["n"] > 0:
            return _json({"ok": False, "error": "asset_busy", "open_incidents": int(busy["n"])}, 409)
        with self.db.tx() as conn:
            conn.execute("DELETE FROM objects WHERE asset_id=?", (aid,))
            conn.execute("DELETE FROM assets WHERE id=?", (aid,))
            conn.execute(
                "INSERT INTO audit_log(at, actor_type, actor_id, entry, asset_id, detail_json, channel)"
                " VALUES(?,?,?,?,?,?,?)",
                (
                    now(), "web_user", sess["username"], "asset_deleted", aid,
                    __import__("json").dumps({"display_name": row["display_name"]}, ensure_ascii=False),
                    "web",
                ),
            )
        return _json({"ok": True})

    async def api_asset_detail(self, request: web.Request) -> web.Response:
        sess = self._require_auth(request)
        asset_id = request.match_info["asset_id"]
        if asset_id not in self._visible_asset_ids(sess):
            return _json({"ok": False, "error": "permission_denied"}, 403)
        row = self.db.query_one("SELECT * FROM assets WHERE id=?", (asset_id,))
        if not row:
            return _json({"ok": False, "error": "not_found"}, 404)
        data = dict(row)
        data["objects"] = [
            dict(o) for o in self.db.query("SELECT * FROM objects WHERE asset_id=?", (asset_id,))
        ]
        try:
            probe = await self.prom.probe_success(asset_id, "")
            data["probe"] = summarize_probe(probe)
        except Exception as e:
            data["probe"] = {"state": "unavailable", "reason": str(e)}
        data["incidents"] = [inc for inc in self.incidents.list_incidents()
                             if inc.get("asset_id") == asset_id][:5]
        return _json({"ok": True, "asset": data})

    async def api_incidents(self, request: web.Request) -> web.Response:
        sess = self._require_auth(request)
        status = request.rel_url.query.get("status", "")
        visible = self._visible_asset_ids(sess)
        all_incs = self.incidents.list_incidents(status=status)
        # S10: 只返回调用者有权资产关联的事件
        filtered = [i for i in all_incs if i.get("asset_id") in visible] if visible else []
        return _json({"ok": True, "incidents": filtered})

    def _incident_execution_view(self, incident: dict) -> dict:
        """附上恢复证据事实。"""
        data = dict(incident)
        inc_id = str(data["id"])
        generation = int(data.get("generation") or 1)
        recovery = {"confirmed": False, "generation": generation, "recorded_at": None,
                    "resolution_basis": data.get("resolution_basis") or "", "evidence": None}
        for row in self.db.query(
            "SELECT id,at,payload_json FROM events WHERE incident_id=? AND type='incident_resolved' ORDER BY id DESC",
            (inc_id,),
        ):
            try:
                payload = json.loads(row["payload_json"] or "{}")
                evidence = payload.get("evidence")
                if (int(payload.get("generation") or 0) != generation or not isinstance(evidence, dict)
                        or int(evidence.get("generation") or 0) != generation or evidence.get("verdict") != "green"):
                    continue
            except (ValueError, TypeError, AttributeError):
                continue
            recovery.update({"confirmed": data.get("status") == "resolved" and data.get("outcome") == "recovered",
                             "recorded_at": row["at"], "event_id": row["id"], "evidence": evidence})
            break
        data.update({"recovery": recovery})
        return data

    async def api_incident_detail(self, request: web.Request) -> web.Response:
        sess = self._require_auth(request)
        inc_id = request.match_info["inc_id"]
        inc = self.incidents.get_incident(inc_id)
        if not inc:
            return _json({"ok": False, "error": "not_found"}, 404)
        if inc.get("asset_id") not in self._visible_asset_ids(sess):
            return _json({"ok": False, "error": "permission_denied"}, 403)
        inc = self._incident_execution_view(inc)
        summary = self._incident_human_summary(inc, None)
        if inc.get("status") != "open":
            summary["why_human"] = ""
            summary["suggestion"] = ("恢复证据已记录。" if inc["recovery"]["confirmed"]
                                     else "事件已关闭，未证实恢复。" if inc.get("status") == "closed"
                                     else "事件已解决，请核对恢复证据。")
        return _json({
            "ok": True,
            "incident": inc,
            "summary": summary,
        })

    def _incident_human_summary(self, inc: dict, action: dict | None = None) -> dict:
        from .fmt import ZH_EVENT, ZH_STAGE, ZH_STATUS, alert_name, readable_reason

        timeline = []
        # 默认优先保证最新事件可见（接口 desc 返回，此处取最新 8 条再正序展示）
        events = list(inc.get("events") or [])
        latest = events[:8] if events else []
        for e in reversed(latest):
            timeline.append({
                "time": e.get("at"),
                "label": ZH_EVENT.get(e.get("type", ""), e.get("title", "")),
                "type": e.get("type", ""),
            })

        what = alert_name(inc.get("title", ""))
        why_human = inc.get("need_human_reason", "")
        zh_reason = readable_reason(why_human) if why_human else ""

        suggestion = ""
        if inc.get("need_human"):
            suggestion = "查看详情后决定下一步"
        elif inc.get("status") == "open":
            suggestion = "持续观察中，稍候刷新"

        return {
            "title": what,
            "status_zh": ZH_STATUS.get(inc.get("status"), inc.get("status")),
            "stage_zh": ZH_STAGE.get(inc.get("stage"), inc.get("stage")),
            "why_human": zh_reason if inc.get("need_human") else "",
            "suggestion": suggestion,
            "timeline": timeline,
        }

    async def api_incident_close(self, request: web.Request) -> web.Response:
        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        inc_id = request.match_info["inc_id"]
        inc = self.incidents.get_incident(inc_id)
        if not inc:
            return _json({"ok": False, "error": "not_found"}, 404)
        if inc.get("asset_id") not in self._visible_asset_ids(sess):
            return _json({"ok": False, "error": "permission_denied"}, 403)
        body = await request.json()
        reason = body.get("reason", "人工关闭")
        # P0-04：closed ≠ recovered，不伪造 resolved_at
        res = self.incidents.close_manual(
            inc_id, reason, actor=sess["username"],
            actor_type="web_user", is_admin=bool(sess.get("is_admin")),
        )
        if not res.get("ok"):
            status = 403 if res.get("error") == "permission_denied" else 404
            return _json({"ok": False, "error": res.get("error", "not_found")}, status)
        self.db.audit(
            "web_user", sess["username"], "incident_closed",
            asset_id=inc.get("asset_id") or "", object_id=inc_id,
            detail={"reason": reason, "outcome": res.get("outcome")},
        )
        return _json({"ok": True, "outcome": res.get("outcome")})

    async def api_audit(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        limit = min(500, int(request.rel_url.query.get("limit", "50")))
        q = request.rel_url.query.get("q", "").strip()
        ts_from = request.rel_url.query.get("from", "")
        ts_to = request.rel_url.query.get("to", "")

        where = []
        params: list[Any] = []
        if q:
            where.append("(entry LIKE ? OR actor_id LIKE ? OR asset_id LIKE ? OR object_id LIKE ? OR detail_json LIKE ?)")
            like = f"%{q}%"
            params.extend([like, like, like, like, like])
        if ts_from:
            try:
                where.append("at>=?")
                params.append(float(ts_from))
            except ValueError:
                pass
        if ts_to:
            try:
                where.append("at<=?")
                params.append(float(ts_to))
            except ValueError:
                pass

        sql = "SELECT * FROM audit_log"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY at DESC LIMIT ?"
        params.append(limit)
        rows = self.db.query(sql, tuple(params))
        return _json({"ok": True, "audit": [dict(r) for r in rows]})

    async def api_notifications(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        failed = self.notifier.failed_summary() if self.notifier else []
        return _json({"ok": True, "failed": failed})

    async def api_notifications_retry(self, request: web.Request) -> web.Response:
        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        body = await request.json()
        n = self.notifier.retry_failed(body.get("id", "")) if self.notifier else 0
        self.db.audit("web_user", sess["username"], "notifications_retry", detail={"count": n})
        return _json({"ok": True, "retried": n})

    # ---- 多消息渠道 ----

    def _channels(self):
        if not self.channel_store:
            raise web.HTTPNotFound(text="channel_store not configured")
        return self.channel_store

    async def api_notify_channels(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        try:
            channels = self._channels().list_meta()
        except Exception as e:
            return _json({"ok": False, "error": str(e)}, 500)
        return _json({"ok": True, "channels": channels})

    async def api_notify_kinds(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        from .notify_channels import list_channel_kinds

        return _json({"ok": True, "kinds": list_channel_kinds()})

    async def api_notify_platforms(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        from .notify_channels import list_platforms

        return _json({"ok": True, "platforms": list_platforms()})

    async def api_notify_aibot_status(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        if not self.aibot_manager:
            return _json({"ok": True, "status": {}})
        return _json({"ok": True, "status": self.aibot_manager.status_all()})

    async def api_notify_aibot_targets(self, request: web.Request) -> web.Response:
        """已发现的推送目标（群 chatid / 单聊 userid）。"""
        self._require_admin(request)
        cid = request.rel_url.query.get("channel_id", "")
        if not cid:
            return _json({"ok": False, "error": "missing_channel_id"}, 400)
        if not self.channel_store:
            return _json({"ok": True, "targets": []})
        meta = self.channel_store.get_meta(cid) or {}
        cfg = meta.get("config") or {}
        return _json(
            {
                "ok": True,
                "targets": self.channel_store.list_seen_targets(cid),
                "selected": list(cfg.get("targets") or []),
            }
        )

    async def api_notify_aibot_targets_save(self, request: web.Request) -> web.Response:
        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        body = await request.json()
        cid = str(body.get("id") or "")
        if not cid:
            return _json({"ok": False, "error": "missing_id"}, 400)
        targets = body.get("targets") or []
        if not isinstance(targets, list):
            return _json({"ok": False, "error": "bad_targets"}, 400)
        try:
            ch = self._channels().set_targets(
                cid, [str(t) for t in targets], actor=sess["username"]
            )
        except Exception as e:
            return _json({"ok": False, "error": getattr(e, "code", str(e))}, 400)
        return _json({"ok": True, "channel": ch})

    async def api_notify_aibot_admins(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        cid = str(request.rel_url.query.get("channel_id") or "")
        store = self._channels()
        channel = store.get_meta(cid)
        if not channel or channel.get("kind") != "wecom_aibot":
            return _json({"ok": False, "error": "not_found", "detail": "智能机器人渠道不存在"}, 404)
        return _json({"ok": True, "users": store.list_seen_users(cid),
                      "selected": channel.get("config", {}).get("admin_user_ids") or []})

    async def api_notify_aibot_admins_save(self, request: web.Request) -> web.Response:
        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        body = await request.json()
        if not isinstance(body, dict) or not isinstance(body.get("admin_user_ids"), list):
            return _json({"ok": False, "error": "bad_admin_user_ids", "detail": "请选择成员 UserID，或留空"}, 400)
        try:
            channel = self._channels().set_admin_user_ids(
                str(body.get("id") or ""), body["admin_user_ids"], actor=sess["username"],
            )
        except Exception as exc:
            return _json({"ok": False, "error": getattr(exc, "code", "error"), "detail": str(exc)}, 400)
        return _json({"ok": True, "channel": channel})

    # ---- 消息记录 ----

    async def api_messages(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        if not self.mlog:
            return _json({"ok": True, "total": 0, "items": [], "limit": 50, "offset": 0})
        q = request.rel_url.query

        def _f(name: str) -> str:
            return str(q.get(name) or "").strip()

        def _t(name: str):
            v = q.get(name)
            if v is None or str(v).strip() == "":
                return None
            try:
                return float(v)
            except Exception:
                return None

        try:
            limit = int(q.get("limit") or 50)
            offset = int(q.get("offset") or 0)
        except Exception:
            limit, offset = 50, 0
        res = self.mlog.list_messages(
            platform=_f("platform"),
            channel_kind=_f("channel_kind"),
            channel_id=_f("channel_id"),
            direction=_f("direction"),
            state=_f("state"),
            q=_f("q"),
            start=_t("start"),
            end=_t("end"),
            limit=limit,
            offset=offset,
        )
        return _json({"ok": True, **res})

    async def api_message_detail(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        if not self.mlog:
            raise web.HTTPNotFound(text="mlog not configured")
        mid = request.match_info["mid"]
        item = self.mlog.get(mid)
        if not item:
            return _json({"ok": False, "error": "not_found"}, 404)
        related = []
        if item.get("reply_log_id"):
            r = self.mlog.get(item["reply_log_id"])
            if r:
                related.append(r)
        if item.get("direction") == "in":
            rows = self.db.query(
                "SELECT id FROM message_log WHERE reply_to=? ORDER BY at ASC LIMIT 5",
                (item["id"],),
            )
            for r in rows:
                if r["id"] != item.get("reply_log_id"):
                    rr = self.mlog.get(r["id"])
                    if rr:
                        related.append(rr)
        return _json({"ok": True, "message": item, "related": related})

    async def api_notify_channel_create(self, request: web.Request) -> web.Response:
        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        body = await request.json()
        try:
            ch = self._channels().create(
                name=body.get("name") or "",
                kind=body.get("kind") or "",
                config=body.get("config") or {},
                secret=body.get("secret") or {},
                enabled=bool(body.get("enabled", True)),
                actor=sess["username"],
            )
        except Exception as e:
            code = getattr(e, "code", "error")
            return _json({"ok": False, "error": code, "detail": str(e)}, 400)
        return _json({"ok": True, "channel": ch})

    async def api_notify_channel_update(self, request: web.Request) -> web.Response:
        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        body = await request.json()
        cid = str(body.get("id") or "")
        if not cid:
            return _json({"ok": False, "error": "missing_id"}, 400)
        try:
            ch = self._channels().update(
                cid,
                name=body.get("name"),
                config=body.get("config"),
                secret=body.get("secret"),
                clear_secret=bool(body.get("clear_secret")),
                enabled=body.get("enabled") if "enabled" in body else None,
                actor=sess["username"],
            )
        except Exception as e:
            code = getattr(e, "code", "error")
            return _json({"ok": False, "error": code, "detail": str(e)}, 400)
        return _json({"ok": True, "channel": ch})

    async def api_notify_channel_delete(self, request: web.Request) -> web.Response:
        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        body = await request.json()
        cid = str(body.get("id") or "")
        if not cid:
            return _json({"ok": False, "error": "missing_id"}, 400)
        try:
            self._channels().delete(cid, actor=sess["username"])
            # S06: 删除渠道立即停止客户端
            if self.aibot_manager:
                try:
                    await self.aibot_manager.stop(cid)
                except Exception:
                    pass
        except Exception as e:
            return _json({"ok": False, "error": str(e)}, 400)
        return _json({"ok": True})

    async def api_notify_channel_enabled(self, request: web.Request) -> web.Response:
        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        body = await request.json()
        cid = str(body.get("id") or "")
        if not cid:
            return _json({"ok": False, "error": "missing_id"}, 400)
        try:
            ch = self._channels().set_enabled(
                cid, bool(body.get("enabled")), actor=sess["username"]
            )
            # S06: 停用渠道立即停止客户端，不等下轮扫描
            if not body.get("enabled") and self.aibot_manager:
                try:
                    await self.aibot_manager.stop(cid)
                except Exception:
                    pass
        except Exception as e:
            return _json({"ok": False, "error": str(e)}, 400)
        return _json({"ok": True, "channel": ch})

    async def api_notify_channel_test(self, request: web.Request) -> web.Response:
        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        body = await request.json()
        cid = str(body.get("id") or "")
        if not cid:
            return _json({"ok": False, "error": "missing_id"}, 400)
        try:
            res = await self._channels().test(cid, actor=sess["username"])
        except Exception as e:
            return _json({"ok": False, "error": str(e)}, 400)
        return _json({"ok": True, "result": res})

    async def api_notify_outbox(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        state = request.rel_url.query.get("state", "")
        limit = min(200, int(request.rel_url.query.get("limit", "50") or 50))
        rows = (
            self.notifier.outbox_summary(limit=limit, state=state)
            if self.notifier
            else []
        )
        failed = self.notifier.failed_summary() if self.notifier else []
        return _json({"ok": True, "outbox": rows, "failed": failed})

    # ---- 节点守望 ----

    async def api_node_watch_heartbeat(self, request: web.Request) -> web.Response:
        """对端心跳入口：HMAC 自鉴权，不走管理员会话。"""
        if not self.nodewatch:
            return _json({"ok": False, "error": "disabled"}, 503)
        try:
            body = await request.json()
        except Exception:
            return _json({"ok": False, "error": "bad_json"}, 400)
        if not isinstance(body, dict):
            return _json({"ok": False, "error": "bad_json"}, 400)
        res = self.nodewatch.handle_heartbeat(body)
        return _json(res, 200 if res.get("ok") else 400)

    async def api_node_watch_status(self, request: web.Request) -> web.Response:
        self._require_admin(request)
        if not self.nodewatch:
            return _json({"ok": True, "enabled": False, "status": {}})
        return _json({"ok": True, "enabled": True, "status": self.nodewatch.status()})

    async def api_node_watch_send_test(self, request: web.Request) -> web.Response:
        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        if not self.nodewatch:
            return _json({"ok": False, "error": "disabled"}, 503)
        res = await self.nodewatch.send_once()
        return _json(res)

    def _nw(self):
        if not self.nodewatch:
            raise web.HTTPNotFound(text="nodewatch not configured")
        return self.nodewatch

    async def api_node_watch_invite_generate(self, request: web.Request) -> web.Response:
        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        nw = self._nw()
        body = await request.json() if request.can_read_body else {}
        if not isinstance(body, dict):
            body = {}
        node_id = str(body.get("node_id") or "").strip()
        url = str(body.get("url") or "").strip()
        if not url:
            # 默认用当前请求推断接收地址
            url = f"http://{request.host}/api/node-watch/heartbeat"
        try:
            ttl = float(body.get("ttl_sec") or 600)
        except (TypeError, ValueError):
            ttl = 600.0
        rotate = bool(body.get("rotate", True))
        res = nw.generate_invite(node_id=node_id, url=url, ttl_sec=ttl, rotate=rotate)
        code = 200 if res.get("ok") else 400
        return _json(res, code)

    async def api_node_watch_invite_parse(self, request: web.Request) -> web.Response:
        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        nw = self._nw()
        body = await request.json()
        res = nw.parse_invite_text(str((body or {}).get("invite") or ""))
        return _json(res, 200 if res.get("ok") else 400)

    async def api_node_watch_invite_apply(self, request: web.Request) -> web.Response:
        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        nw = self._nw()
        body = await request.json()
        if not isinstance(body, dict):
            return _json({"ok": False, "error": "bad_json"}, 400)
        interval_raw = body.get("interval_sec")
        interval_sec = None
        if interval_raw is not None and str(interval_raw).strip() != "":
            try:
                interval_sec = float(interval_raw)
            except (TypeError, ValueError):
                return _json({"ok": False, "error": "bad_interval_sec"}, 400)
        res = nw.apply_invite(
            str(body.get("invite") or ""),
            expected_fp=str(body.get("fp") or ""),
            interval_sec=interval_sec,
        )
        return _json(res, 200 if res.get("ok") else 400)

    async def api_node_watch_settings(self, request: web.Request) -> web.Response:
        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        nw = self._nw()
        body = await request.json() if request.can_read_body else {}
        if not isinstance(body, dict):
            return _json({"ok": False, "error": "bad_json"}, 400)
        kwargs: dict = {}
        if "interval_sec" in body and body.get("interval_sec") is not None:
            try:
                kwargs["interval_sec"] = float(body.get("interval_sec"))
            except (TypeError, ValueError):
                return _json({"ok": False, "error": "bad_interval_sec"}, 400)
        if "timeout_sec" in body and body.get("timeout_sec") is not None:
            try:
                kwargs["timeout_sec"] = float(body.get("timeout_sec"))
            except (TypeError, ValueError):
                return _json({"ok": False, "error": "bad_timeout_sec"}, 400)
        if "public_base_url" in body:
            kwargs["public_base_url"] = body.get("public_base_url") or ""
        res = nw.update_settings(**kwargs)
        return _json(res, 200 if res.get("ok") else 400)

    # ---- 主机资源监控 ----

    def _monitor(self):
        if not self.host_monitor:
            raise web.HTTPNotFound(text="host_monitor not configured")
        return self.host_monitor

    async def _prom_business_items(self, asset: dict) -> tuple[list[dict], list[dict]]:
        from .business import prometheus_checks

        key = (asset["id"], asset.get("prom_asset") or asset["id"])
        cache = getattr(self, "_business_cache", {})
        cached = cache.get(key)
        if cached and time.time() - cached[0] < 5:
            return cached[1]
        result = await prometheus_checks(self.prom, asset)
        cache[key] = (time.time(), result)
        self._business_cache = {entry: value for entry, value in cache.items() if time.time() - value[0] < 5}
        return result

    def _monitor_firing(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for episode in self.db.query("SELECT asset_id,labels_json FROM alert_episodes WHERE status='firing' AND (source_state IS NULL OR source_state='firing')"):
            try:
                labels = json.loads(episode["labels_json"] or "{}")
            except (TypeError, ValueError):
                labels = {}
            severity = str(labels.get("severity") or "warning").lower()
            out.setdefault(str(episode["asset_id"] or ""), []).append(severity)
        return out

    async def api_monitor_business(self, request: web.Request) -> web.Response:
        sess = self._require_auth(request)
        asset_id = request.match_info["asset_id"]
        row = self.db.query_one("SELECT id,display_name,prom_asset FROM assets WHERE id=?", (asset_id,))
        if not row:
            return _json({"ok": False, "error": "not_found", "message": "这台主机已不存在，请重新选择。"}, 404)
        if asset_id not in self._visible_asset_ids(sess):
            return _json({"ok": False, "error": "denied", "message": "当前账户不能查看这台主机。"}, 403)
        items, errors = [], []
        probe_allowed = asset_id in self._visible_asset_ids(sess)
        if probe_allowed:
            prom_items, prom_errors = await self._prom_business_items(dict(row))
            items.extend(prom_items)
            errors.extend(prom_errors)
        else:
            errors.append({"source": "prometheus", "message": "当前账户没有查看 Prometheus 业务检查的权限。"})
        from .business import host_health_view
        view = host_health_view(
            prom_items=[item for item in items if item.get("source") == "prometheus"],
            prom_errors=[error for error in errors if error.get("source") == "prometheus"],
            firing_severities=self._monitor_firing().get(asset_id, []),
        )
        return _json({"ok": True, "asset": dict(row), "items": items, "errors": errors,
                      **{key: view[key] for key in ("overall", "monitor_sources", "warnings")}})

    async def api_monitor_hosts(self, request: web.Request) -> web.Response:
        sess = self._require_auth(request)
        from .business import host_health_view

        rows = self.db.query(
            "SELECT id, display_name, prom_asset, enabled FROM assets ORDER BY id ASC"
        )
        visible = self._visible_asset_ids(sess)
        assets = [dict(r) for r in rows if r["id"] in visible]
        try:
            status = await self._monitor().hosts_status(assets)
        except Exception as e:
            status = [{"asset_id": asset["id"], "state": "collect_error", "error": str(e)[:200],
                       "summary": {}} for asset in assets]

        # 统一健康：指标 + required checks + 业务检查 + 当前 firing（不吸收历史未结案）
        by_id = {s.get("asset_id"): s for s in status}
        firing_by_asset = self._monitor_firing()

        out = []
        for a in assets:
            aid = a["id"]
            item = dict(by_id.get(aid) or {
                "asset_id": aid,
                "display_name": a.get("display_name") or aid,
                "prom_asset": a.get("prom_asset") or aid,
                "state": "no_data",
                "error": "",
                "summary": {},
            })
            metric_state = item.get("state") or ""
            metric_error = item.get("error") or ""

            prom_items, prom_errors = await self._prom_business_items(a)
            view = host_health_view(
                prom_items=prom_items,
                metric_state=metric_state,
                metric_error=metric_error,
                prom_errors=prom_errors,
                firing_severities=firing_by_asset.get(aid, []),
            )
            hh = view["health_dot"]
            item["health"] = hh
            item["metric_state"] = metric_state
            item["state"] = hh["state"]  # 对外五态
            item["firing"] = view["firing"]
            item["host"] = a.get("host") or ""
            item.update({key: view[key] for key in ("overall", "monitor_sources", "warnings")})
            out.append(item)
        return _json({"ok": True, "hosts": out})

    async def api_monitor_host(self, request: web.Request) -> web.Response:
        sess = self._require_auth(request)
        asset_id = request.match_info["asset_id"]
        range_key = request.rel_url.query.get("range", "1h")
        if asset_id not in self._visible_asset_ids(sess):
            return _json({"ok": False, "error": "denied"}, 403)
        row = self.db.query_one(
            "SELECT id, display_name, prom_asset, host FROM assets WHERE id=?", (asset_id,)
        )
        if not row:
            return _json({"ok": False, "error": "not_found"}, 404)
        prom_asset = row["prom_asset"] or asset_id
        try:
            overview = await self._monitor().host_overview(prom_asset)
        except Exception as e:
            overview = {"asset_id": prom_asset, "state": "collect_error", "error": str(e)[:200], "metrics": {}}
        try:
            history = await self._monitor().host_history(prom_asset, range_key)
        except Exception as e:
            history = {"asset_id": prom_asset, "range": range_key, "state": "collect_error", "error": str(e)[:200], "metrics": {}}
        from .business import host_health_view

        prom_items, prom_errors = await self._prom_business_items(dict(row))
        if history.get("error"):
            prom_errors = [*prom_errors, {"source": "prometheus", "message": "资源历史指标暂不可用。", "optional": True}]
        view = host_health_view(
            prom_items=prom_items,
            metric_state=overview.get("state", ""),
            metric_error=overview.get("error", ""),
            prom_errors=prom_errors,
            firing_severities=self._monitor_firing().get(asset_id, []),
        )
        view["monitor_sources"]["prometheus"].update(history_state=history.get("state", ""),
                                                     history_error=history.get("error", ""))
        health = view["health_dot"]
        # 未接入监控：明确区分，不伪装成采集故障
        not_onboarded = self._monitor_not_onboarded(overview)
        panels = await self._dashboards().render(asset_id, history, range_key)
        return _json(
            {
                "ok": True,
                "asset": dict(row),
                "overview": overview,
                "history": history,
                "panels": panels,
                "health": health,
                "monitor_not_configured": not_onboarded,
                "prometheus_url": getattr(self.prom, "base_url", ""),
                **{key: view[key] for key in ("overall", "monitor_sources", "warnings")},
            }
        )

    # ---- 面板 ----

    def _dashboards(self):
        from .dashboards import Dashboards
        return Dashboards(self.db, self.prom)

    def _panel_scope_visible(self, user, panel):
        scope = panel.get("scope", "global")
        return scope == "global" or isinstance(scope, str) and scope.startswith("asset:") and scope[6:] in self._visible_asset_ids(user)

    async def api_dashboard_list(self, request):
        user = self._require_auth(request)
        from .dashboards import METRICS
        aid = request.rel_url.query.get("asset_id", "")
        if aid and aid not in self._visible_asset_ids(user):
            return _json({"ok": False, "error": "asset_not_found"}, 404)
        return _json({"ok": True, "panels": [p for p in self._dashboards().list(aid) if self._panel_scope_visible(user, p)], "metrics": METRICS})

    async def api_dashboard_save(self, request):
        user = self._require_admin(request)
        self._check_csrf(request, user)
        from .dashboards import PanelError
        try:
            body = await request.json()
            if not isinstance(body, dict) or not self._panel_scope_visible(user, body):
                raise PanelError("面板范围不可用")
            return _json(self._dashboards().upsert(body, actor=user["username"]))
        except (ValueError, TypeError) as error:
            return _json({"ok": False, "error": "invalid_panel", "message": str(error)}, 400)

    async def api_dashboard_remove(self, request):
        user = self._require_admin(request)
        self._check_csrf(request, user)
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("请求格式不正确")
            return _json(self._dashboards().remove(request.match_info["pid"], revision=body.get("revision"), actor=user["username"]))
        except (ValueError, TypeError) as error:
            return _json({"ok": False, "error": "invalid_panel", "message": str(error)}, 400)

    async def api_dashboard_preview(self, request):
        user = self._require_auth(request)
        self._check_csrf(request, user)
        from .dashboards import PanelError
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise PanelError("请求格式不正确")
            aid = body.get("asset_id", "")
            if aid not in self._visible_asset_ids(user):
                raise PanelError("主机不可用")
            panel = self._dashboards().validate(body.get("panel"))
            history = {}
            if panel["source"] == "metric":
                row = self.db.query_one("SELECT prom_asset FROM assets WHERE id=?", (aid,))
                history = await self._monitor().host_history(row["prom_asset"] or aid, body.get("range", "1h"))
            return _json(await self._dashboards().evaluate(panel, asset_id=aid, history=history, range_key=body.get("range", "1h")))
        except (ValueError, TypeError) as error:
            return _json({"ok": False, "error": "invalid_panel", "message": str(error)}, 400)

    async def api_prom_probe(self, request: web.Request) -> web.Response:
        sess = self._require_auth(request)
        asset = request.rel_url.query.get("asset", "")
        service = request.rel_url.query.get("service", "")
        # 查询使用登记对象名称
        service_label = service
        if service:
            row = self.db.query_one(
                "SELECT id, name FROM objects WHERE asset_id=? AND (id=? OR name=?)",
                (asset, service, service),
            )
            if row:
                service_label = row["name"]
        if asset and asset not in self._visible_asset_ids(sess):
            return _json({"ok": False, "error": "denied"}, 403)
        try:
            data = await self.prom.probe_success(asset, service_label)
            return _json({"ok": True, "summary": summarize_probe(data), "raw": data})
        except Exception as e:
            return _json({"ok": False, "error": str(e)}, 502)

    # ---- Prometheus 配置管理（v0.6.x）----

    def _promconfig(self):
        if not self.promconfig:
            raise web.HTTPNotFound(text=json.dumps({"error": "promconfig_not_configured"}))
        return self.promconfig

    def _require_asset(self, asset_id: str) -> dict[str, Any]:
        """资产必须存在且启用；禁止任意字符串进入执行链。"""
        asset_id = (asset_id or "").strip()
        if not asset_id:
            raise web.HTTPBadRequest(text=json.dumps({"error": "asset_id_required"}))
        row = self.db.query_one(
            "SELECT id, display_name, prom_asset, enabled FROM assets WHERE id=?", (asset_id,)
        )
        if not row:
            raise web.HTTPNotFound(text=json.dumps({"error": "asset_not_found"}))
        if not row["enabled"]:
            raise web.HTTPForbidden(text=json.dumps({"error": "asset_disabled"}))
        return dict(row)

    def _account_capability(self, sess: dict, capability: str, asset_id: str = "*", object_id: str = "*") -> dict[str, Any]:
        """Authenticated viewers read; admins may submit explicit human writes."""
        from .capabilities import get_capability

        try:
            cap = get_capability(capability)
        except KeyError:
            return {"allowed": False, "require_approval": False, "reason": "unknown_capability"}
        authenticated = bool(sess and sess.get("username"))
        allowed = authenticated and (cap.kind == "read" or bool(sess.get("is_admin")))
        return {"allowed": allowed, "require_approval": False, "auto_allowed": False,
                "decision": "automatic" if allowed else "forbidden",
                "reason": "authenticated_console_role" if allowed else "admin_required" if authenticated else "unauthorized",
                "source": "console_role"}

    def _check_prom_write(self, request: web.Request, *, asset_id: str = "*") -> dict[str, Any]:
        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        return sess

    def _check_prom_read(self, request: web.Request) -> dict[str, Any]:
        return self._require_auth(request)

    async def api_promconfig_overview(self, request: web.Request) -> web.Response:
        self._check_prom_read(request)
        try:
            data = await self._promconfig().overview()
            return _json({"ok": True, **data})
        except Exception as e:
            return _json({"ok": False, "error": str(e)}, 502)

    async def api_promconfig_config(self, request: web.Request) -> web.Response:
        self._check_prom_read(request)
        try:
            data = await self._promconfig().read_config()
            return _json(data)
        except Exception as e:
            return _json({"ok": False, "error": str(e)}, 502)

    async def api_promconfig_targets(self, request: web.Request) -> web.Response:
        self._check_prom_read(request)
        try:
            data = await self._promconfig().list_targets()
            return _json(data)
        except Exception as e:
            return _json({"ok": False, "error": str(e)}, 502)

    async def api_promconfig_target_add(self, request: web.Request) -> web.Response:
        sess = self._check_prom_write(request)
        body = await request.json()
        try:
            data = await self._promconfig().add_target(
                address=body.get("address") or "",
                labels=body.get("labels") or {},
                probe=body.get("probe"),
                actor=sess["username"],
            )
            return _json(data)
        except Exception as e:
            from .promconfig import PromConfigError

            code = getattr(e, "code", "error")
            return _json({"ok": False, "error": code, "detail": str(e)}, 400)

    async def api_promconfig_target_update(self, request: web.Request) -> web.Response:
        sess = self._check_prom_write(request)
        body = await request.json()
        try:
            data = await self._promconfig().update_target(
                address=body.get("address") or "",
                new_address=body.get("new_address") or None,
                labels=body.get("labels"),
                actor=sess["username"],
            )
            return _json(data)
        except Exception as e:
            return _json({"ok": False, "error": getattr(e, "code", "error"), "detail": str(e)}, 400)

    async def api_promconfig_target_delete(self, request: web.Request) -> web.Response:
        sess = self._check_prom_write(request)
        body = await request.json()
        try:
            data = await self._promconfig().delete_target(
                address=body.get("address") or "", actor=sess["username"]
            )
            return _json(data)
        except Exception as e:
            return _json({"ok": False, "error": getattr(e, "code", "error"), "detail": str(e)}, 400)

    async def api_promconfig_job_delete(self, request: web.Request) -> web.Response:
        sess = self._check_prom_write(request)
        body = await request.json()
        try:
            data = await self._promconfig().delete_job(
                job_name=body.get("job_name") or "", actor=sess["username"]
            )
            return _json(data)
        except Exception as e:
            return _json({"ok": False, "error": getattr(e, "code", "error"), "detail": str(e)}, 400)

    async def api_promconfig_rules(self, request: web.Request) -> web.Response:
        self._check_prom_read(request)
        try:
            data = await self._promconfig().read_rules()
            return _json(data)
        except Exception as e:
            return _json({"ok": False, "error": str(e)}, 502)

    async def api_promconfig_rule_templates(self, request: web.Request) -> web.Response:
        self._check_prom_read(request)
        try:
            return _json({"ok": True, "templates": await self._promconfig().list_templates()})
        except Exception as e:
            return _json({"ok": False, "error": str(e)}, 502)

    async def api_promconfig_rule_apply_template(self, request: web.Request) -> web.Response:
        sess = self._check_prom_write(request)
        body = await request.json()
        try:
            data = await self._promconfig().apply_template(
                template_id=body.get("template_id") or "",
                enabled=bool(body.get("enabled", True)),
                threshold=body.get("threshold"),
                duration=body.get("duration"),
                severity=body.get("severity"),
                actor=sess["username"],
            )
            return _json(data)
        except Exception as e:
            return _json({"ok": False, "error": getattr(e, "code", "error"), "detail": str(e)}, 400)

    async def api_promconfig_rule_update(self, request: web.Request) -> web.Response:
        sess = self._check_prom_write(request)
        body = await request.json()
        try:
            data = await self._promconfig().update_rule(
                file_path=body.get("file_path") or "",
                alert=body.get("alert") or "",
                expr=body.get("expr"),
                duration=body.get("duration"),
                severity=body.get("severity"),
                enabled=body.get("enabled"),
                actor=sess["username"],
            )
            return _json(data)
        except Exception as e:
            return _json({"ok": False, "error": getattr(e, "code", "error"), "detail": str(e)}, 400)

    async def api_promconfig_validate(self, request: web.Request) -> web.Response:
        sess = self._check_prom_write(request)
        try:
            data = await self._promconfig().validate_and_reload(actor=sess["username"])
            return _json(data)
        except Exception as e:
            return _json({"ok": False, "error": str(e)}, 502)

    async def api_promconfig_rollback(self, request: web.Request) -> web.Response:
        sess = self._check_prom_write(request)
        body = await request.json()
        try:
            data = await self._promconfig().rollback_last(
                path=body.get("path") or "", actor=sess["username"]
            )
            return _json(data)
        except Exception as e:
            return _json({"ok": False, "error": getattr(e, "code", "error"), "detail": str(e)}, 400)

    # ---- alertmanager ----

    async def hook_alertmanager(self, request: web.Request) -> web.Response:
        auth = request.headers.get("Authorization", "")
        supplied = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not self.webhook_token or not hmac.compare_digest(supplied, self.webhook_token):
            return _json({"ok": False, "error": "unauthorized"}, 401)
        try:
            payload = await request.json()
        except Exception:
            return _json({"ok": False, "error": "bad_json"}, 400)
        if not self.alert_ingest:
            return _json({"ok": False, "error": "ingest_unavailable"}, 503)
        try:
            res = self.alert_ingest.ingest_webhook(payload)
        except ValueError as e:
            return _json({"ok": False, "error": str(e)}, 400)
        # 接收成功以 DB 为准；QQ 失败不改变接收事实
        return _json({"ok": True, **res})

    # ---- 外部事务 ----

    def _ext(self):
        if not self.exttx:
            raise web.HTTPNotFound(text=json.dumps({"error": "exttx_disabled"}))
        return self.exttx

    async def api_ext_report(self, request: web.Request) -> web.Response:
        """外部上报入口：独立 Token，无会话权限。"""
        from .exttx import ExtTxError

        svc = self._ext()
        auth = request.headers.get("Authorization", "")
        raw = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not raw:
            raw = request.headers.get("X-Ext-Token", "").strip()
        try:
            who = svc.authenticate_token(raw)
        except ExtTxError as e:
            return _json({"ok": False, "error": e.code}, 401)
        try:
            body = await request.json()
        except Exception:
            return _json({"ok": False, "error": "bad_json"}, 400)
        if not isinstance(body, dict):
            return _json({"ok": False, "error": "bad_json"}, 400)
        body_key = str(body.get("event_key") or "").strip()
        if body_key and body_key != who["event_key"]:
            self.db.audit(
                "ext_token", who["token_id"], "ext_report_denied",
                detail={"event_key": body_key[:40], "hint": who.get("token_hint", "")},
            )
            return _json({"ok": False, "error": "event_key_mismatch"}, 403)
        try:
            res = svc.report(
                body,
                token_hint=who.get("token_hint", ""),
                received_at=now(),
            )
        except ExtTxError as e:
            return _json({"ok": False, "error": e.code, "detail": e.detail}, 400)
        return _json(res)

    async def api_ext_transactions(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        return _json({"ok": True, "transactions": self._ext().list_transactions()})

    async def api_ext_transaction_create(self, request: web.Request) -> web.Response:
        from .exttx import ExtTxError

        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        body = await request.json() if request.can_read_body else {}
        if not isinstance(body, dict):
            body = {}
        try:
            tx = self._ext().create_transaction(body, actor=sess.get("username", ""))
        except ExtTxError as e:
            return _json({"ok": False, "error": e.code, "detail": e.detail}, 400)
        return _json({"ok": True, "transaction": tx})

    async def api_ext_transaction_update(self, request: web.Request) -> web.Response:
        from .exttx import ExtTxError

        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        body = await request.json() if request.can_read_body else {}
        if not isinstance(body, dict):
            body = {}
        try:
            tx = self._ext().update_transaction(
                request.match_info["tid"], body, actor=sess.get("username", "")
            )
        except ExtTxError as e:
            code = 404 if e.code == "not_found" else 400
            return _json({"ok": False, "error": e.code, "detail": e.detail}, code)
        return _json({"ok": True, "transaction": tx})

    async def api_ext_transaction_enabled(self, request: web.Request) -> web.Response:
        from .exttx import ExtTxError

        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        body = await request.json() if request.can_read_body else {}
        if not isinstance(body, dict):
            body = {}
        try:
            tx = self._ext().set_enabled(
                request.match_info["tid"],
                bool(body.get("enabled", True)),
                actor=sess.get("username", ""),
            )
        except ExtTxError as e:
            code = 404 if e.code == "not_found" else 400
            return _json({"ok": False, "error": e.code, "detail": e.detail}, code)
        return _json({"ok": True, "transaction": tx})

    async def api_ext_transaction_delete(self, request: web.Request) -> web.Response:
        from .exttx import ExtTxError

        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        try:
            res = self._ext().delete_transaction(
                request.match_info["tid"], actor=sess.get("username", "")
            )
        except ExtTxError as e:
            code = 404 if e.code == "not_found" else 400
            return _json({"ok": False, "error": e.code, "detail": e.detail}, code)
        return _json(res)

    async def api_ext_token_issue(self, request: web.Request) -> web.Response:
        from .exttx import ExtTxError

        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        try:
            res = self._ext().issue_token(
                request.match_info["tid"], actor=sess.get("username", "")
            )
        except ExtTxError as e:
            code = 404 if e.code == "not_found" else 400
            return _json({"ok": False, "error": e.code, "detail": e.detail}, code)
        return _json(res)

    async def api_ext_token_rotate(self, request: web.Request) -> web.Response:
        from .exttx import ExtTxError

        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        body = await request.json() if request.can_read_body else {}
        if not isinstance(body, dict):
            body = {}
        old_id = str(body.get("old_token_id") or "").strip()
        try:
            res = self._ext().rotate_token(
                request.match_info["tid"], old_id, actor=sess.get("username", "")
            )
        except ExtTxError as e:
            code = 404 if e.code == "not_found" else 400
            return _json({"ok": False, "error": e.code, "detail": e.detail}, code)
        return _json(res)

    async def api_ext_token_revoke(self, request: web.Request) -> web.Response:
        from .exttx import ExtTxError

        sess = self._require_admin(request)
        self._check_csrf(request, sess)
        try:
            res = self._ext().revoke_token(
                request.match_info["token_id"], actor=sess.get("username", "")
            )
        except ExtTxError as e:
            code = 404 if e.code == "not_found" else 400
            return _json({"ok": False, "error": e.code, "detail": e.detail}, code)
        return _json(res)

    async def api_ext_runs(self, request: web.Request) -> web.Response:
        self._require_auth(request)
        q = request.rel_url.query
        try:
            limit = int(q.get("limit", "50"))
        except ValueError:
            limit = 50
        runs = self._ext().list_runs(request.match_info["tid"], limit=limit)
        return _json({"ok": True, "runs": runs})
