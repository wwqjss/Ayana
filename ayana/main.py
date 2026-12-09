"""Ayana 入口：装配监控/告警/推送服务、Web、OneBot、后台任务。"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys
import time
from pathlib import Path

from aiohttp import web

from . import VERSION
from .alertmanager import AlertIngest
from .auth import AuthService
from .config import default_config_path, load_config
from .db import Database, now
from .incidents import IncidentService
from .instance import acquire_single_instance_lock
from .notify import Notifier
from .watchdog import Watchdog
from .notify_channels import ChannelStore
from .monitor import HostMonitor
from .wecom_aibot import WeComAibotManager
from .wecom_bot import WeComBot
from .messagelog import MessageLog
from .onewbot import OneBotServer
from .access import AccessControl
from .prom import PromClient
from .promconfig import build_prom_config_service
from .exttx import ExtTxService
from .qqbot import QQBot
from .web import WebApp

log = logging.getLogger("ayana")


def setup_logging(level: str, log_file: str | None = None) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file:
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        handlers=handlers,
    )


class App:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.db = Database(cfg["db_path"])
        import os
        log.info("db path resolved to: %s (base_dir=%s) cwd=%s abs=%s",
                 self.db.path, cfg.get("base_dir", ""), os.getcwd(), os.path.abspath(self.db.path))
        dedicated = str(cfg.get("web_auth_pepper") or "")
        onewbot = str(cfg.get("onewbot_token") or "")
        pepper = dedicated or onewbot
        legacy: list[str] = []
        if dedicated and onewbot and dedicated != onewbot:
            # 专用 pepper：历史哈希可能用 onewbot_token，登录成功后自动迁移
            legacy = [onewbot]
        if not dedicated:
            log.warning(
                "web_auth_pepper not set; falling back to onewbot_token for password pepper. "
                "Set AYANA_WEB_AUTH_PEPPER to a dedicated secret."
            )
        self.auth = AuthService(
            self.db,
            pepper=pepper,
            session_ttl=int(cfg.get("web_session_ttl_sec", 43200)),
            max_failed=int(cfg.get("web_max_failed_logins", 8)),
            lockout=int(cfg.get("web_lockout_sec", 900)),
            totp_key=cfg.get("totp_encrypt_key") or "",
            legacy_peppers=legacy,
        )
        self.policy = AccessControl(self.db, admin_qq=str(cfg.get("admin_qq") or ""),
                                    admin_wecom_users=cfg.get("admin_wecom_users") or [])
        self.prom = PromClient(cfg.get("prometheus_url", "http://127.0.0.1:9090"))
        # 首登/设置页写入的运行时覆盖（DB meta），优先于 config.json
        try:
            _prow = self.db.query_one("SELECT value FROM meta WHERE key='prometheus_url'")
            if _prow and str(_prow["value"] or "").strip():
                self.prom.base_url = str(_prow["value"]).strip().rstrip("/")
                log.info("prometheus_url overridden from meta: %s", self.prom.base_url)
        except Exception as e:
            log.warning("load prometheus_url meta failed: %s", e)
        self.incidents = IncidentService(self.db)
        self.notifier = Notifier(self.db, default_target="")
        self.alert_ingest = AlertIngest(self.db, incidents=self.incidents, notifier=self.notifier)
        self.notifier.set_default_target(
            f"user:{cfg['admin_qq']}" if cfg.get("admin_qq") else ""
        )
        self.channel_store = ChannelStore(
            self.db,
            master_key=cfg.get("notify_channel_key") or "",
        )
        self.notifier.set_channel_store(self.channel_store)
        self.incidents.notifier = self.notifier
        self.watchdog = Watchdog(self.db, self.incidents, notifier=self.notifier)
        self._node_name = str(cfg.get("node_name") or "")
        self.host_monitor = HostMonitor(self.prom)
        try:
            self.promconfig = build_prom_config_service(
                self.db, cfg, prom=self.prom
            )
        except Exception as e:
            log.warning("promconfig disabled: %s", e)
            self.promconfig = None
        self.exttx = ExtTxService(
            self.db,
            incidents=self.incidents,
            notifier=self.notifier,
            pepper=cfg.get("web_auth_pepper") or "",
        )
        self.aibot_manager = WeComAibotManager()
        self.channel_store.set_aibot_manager(self.aibot_manager)
        self.mlog = MessageLog(self.db)
        self.channel_store.set_mlog(self.mlog)
        # 节点守望：心跳收发 + 失联检测（默认关闭，配置后启用）
        try:
            from .nodewatch import NodeWatchService

            self.nodewatch = NodeWatchService(
                self.db,
                config=cfg.get("node_watch") or {},
                notifier=self.notifier,
                channel_store=self.channel_store,
                config_path=str(Path(cfg.get("base_dir") or ".") / "config.json"),
            )
        except Exception as e:
            log.warning("nodewatch disabled: %s", e)
            self.nodewatch = None
        self.ob = OneBotServer(cfg["onewbot_token"], int(cfg.get("self_id") or 0))
        self.qq = QQBot(
            self.db,
            self.ob,
            self.incidents,
            self.policy,
            self.notifier,
            admin_qq=str(cfg.get("admin_qq") or ""),
            admin_wecom_users=cfg.get("admin_wecom_users") or [],
            channel_store=self.channel_store,
            version=VERSION,
        )
        self.webapp = WebApp(
            self.db,
            self.auth,
            self.policy,
            self.incidents,
            self.prom,
            static_dir=Path(__file__).resolve().parent / "static",
            version=VERSION,
            webhook_token=cfg.get("webhook_token") or "",
            alert_ingest=self.alert_ingest,
            notifier=self.notifier,
            channel_store=self.channel_store,
            host_monitor=self.host_monitor,
            aibot_manager=self.aibot_manager,
            mlog=self.mlog,
            promconfig=self.promconfig,
            nodewatch=getattr(self, "nodewatch", None),
            exttx=self.exttx,
            alertmanager_webhook_path=cfg.get("alertmanager_webhook_path") or "/hooks/alertmanager",
        )
        self._stop = asyncio.Event()
        self._bg_tasks: list[asyncio.Task] = []

    def _write_bootstrap_password(self, password: str) -> None:
        """一次性口令文件：与 DB 同目录、O_EXCL、0600、拒符号链接。"""
        try:
            db_path = Path(self.db.path).resolve()
            pw_path = db_path.parent / "bootstrap-admin.password"
            if pw_path.is_symlink() or pw_path.exists():
                log.warning(
                    "BOOTSTRAP admin created; password file already exists or is a symlink, not overwritten: %s",
                    pw_path,
                )
                return
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            fd = os.open(str(pw_path), flags, 0o600)
            try:
                os.write(fd, (password + "\n").encode("utf-8"))
            finally:
                os.close(fd)
            log.warning(
                "BOOTSTRAP admin created; one-time password file: %s (mode 600). "
                "Change password after first login and delete the file.",
                pw_path,
            )
        except Exception as e:
            log.warning(
                "BOOTSTRAP admin created but one-time password file was not written (%s). "
                "Password was not logged; reset via ops if lost.",
                type(e).__name__,
            )

    def _write_setup_token(self, token: str) -> Path | None:
        """Setup Token 文件：与 DB 同目录、O_EXCL、0600、拒符号链接。Token 不进日志。"""
        try:
            db_path = Path(self.db.path).resolve()
            tok_path = db_path.parent / "setup-admin.token"
            if tok_path.is_symlink():
                log.warning("setup token path is a symlink, not written: %s", tok_path)
                return None
            if tok_path.exists():
                # 已有未消费的 token 文件：不覆盖，便于用户仍可打开
                log.info("setup token file already exists: %s", tok_path)
                return tok_path
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            fd = os.open(str(tok_path), flags, 0o600)
            try:
                os.write(fd, (token + "\n").encode("utf-8"))
            finally:
                os.close(fd)
            log.warning(
                "SETUP registration open; one-time token file: %s (mode 600). "
                "Open the web console and register the admin account with this token.",
                tok_path,
            )
            return tok_path
        except Exception as e:
            log.warning("setup token file was not written (%s)", type(e).__name__)
            return None

    async def start(self) -> None:
        # 一次性 Token 注册门闩：不单凭用户数=0 开放
        try:
            setup = self.auth.ensure_setup_initialized()
            if setup.get("token"):
                self._write_setup_token(str(setup["token"]))
                setup["token"] = ""
            log.info("setup state: %s", setup.get("state"))
        except Exception as e:
            log.warning("setup init failed: %s", e)

        ws_app = web.Application()
        ws_app.router.add_get(self.cfg.get("ws_path", "/ws"), self.ob.handle_ws)
        http_app = self.webapp.build()

        ws_runner = web.AppRunner(ws_app)
        http_runner = web.AppRunner(http_app)
        await ws_runner.setup()
        await http_runner.setup()
        ws_site = web.TCPSite(
            ws_runner, self.cfg.get("ws_host", "127.0.0.1"), int(self.cfg.get("ws_port", 6199))
        )
        http_site = web.TCPSite(
            http_runner, self.cfg.get("http_host", "127.0.0.1"), int(self.cfg.get("http_port", 6200))
        )
        await ws_site.start()
        await http_site.start()
        log.info("Ayana v%s ws=%s:%s%s http=%s:%s", VERSION,
                 self.cfg.get("ws_host"), self.cfg.get("ws_port"), self.cfg.get("ws_path"),
                 self.cfg.get("http_host"), self.cfg.get("http_port"))

        # 后台：outbox、周期对账、事件关联、检查调度
        self._bg_tasks.append(asyncio.create_task(self._bg_outbox()))
        self._bg_tasks.append(asyncio.create_task(self._bg_reconcile()))
        self._bg_tasks.append(asyncio.create_task(self._bg_correlate()))
        self._bg_tasks.append(asyncio.create_task(self._bg_maintenance()))
        self._bg_tasks.append(asyncio.create_task(self._bg_watchdog()))

        # 推送通道：QQ 走 OneBot；多渠道由 ChannelStore 路由
        async def _sender(target: str, body: str) -> bool:
            return await self.ob.send_to_target(target, body)

        self.notifier.set_sender(_sender)
        self.channel_store.set_qq_sender(_sender)
        self.wecom_bot = WeComBot(self.qq, self.aibot_manager, self.channel_store, self.mlog,
                                  node_name=str(getattr(self, "_node_name", "") or ""))
        self.qq.mlog = self.mlog
        self.aibot_manager._on_message = self.wecom_bot.on_channel_frame
        # 全新安装不预置任何通知渠道（含 QQ）；由用户主动添加。
        self._bg_tasks.append(asyncio.create_task(self._bg_aibot()))
        self._bg_tasks.append(asyncio.create_task(self._bg_ext_watch()))

        if getattr(self, "nodewatch", None):
            try:
                self.nodewatch.start()
                log.info(
                    "node-watch started send=%s recv=%s",
                    self.nodewatch.enabled_send(),
                    self.nodewatch.enabled_recv(),
                )
            except Exception:
                log.exception("node-watch start failed")

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self._stop.set)
            except NotImplementedError:
                pass
        await self._stop.wait()
        log.info("shutting down")
        if getattr(self, "nodewatch", None):
            try:
                await self.nodewatch.stop()
            except Exception:
                pass
        for t in self._bg_tasks:
            t.cancel()
        await asyncio.gather(*(task for task in self._bg_tasks if isinstance(task, asyncio.Future)), return_exceptions=True)
        try:
            await self.aibot_manager.stop_all()
        except Exception:
            pass
        await ws_runner.cleanup()
        await http_runner.cleanup()

    async def _bg_ext_watch(self) -> None:
        """外部事务：running 超时 + 心跳失联 + 计划漏跑。"""
        while not self._stop.is_set():
            try:
                self.exttx.watch_tick()
            except Exception:
                log.exception("ext watch tick failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=60)
            except asyncio.TimeoutError:
                pass

    async def _bg_outbox(self) -> None:
        while not self._stop.is_set():
            try:
                self.notifier.compensate_missing()
                await self.notifier.flush()
                self.db.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES('worker_outbox_last_ok', ?)",
                    (str(time.time()),),
                )
            except Exception:
                log.exception("outbox flush failed")
            await asyncio.sleep(3)

    async def _bg_aibot(self) -> None:
        """维持企微智能机器人长连接（一渠道一连接）。"""
        while not self._stop.is_set():
            try:
                chans = self.channel_store.list_enabled()
                enabled_aibot_ids = set()
                log.info("bg_aibot scanning %d channels", len(chans))
                for ch in chans:
                    if ch.get("kind") != "wecom_aibot":
                        continue
                    log.info("bg_aibot found wecom_aibot channel %s", ch.get("id"))
                    enabled_aibot_ids.add(ch["id"])
                    try:
                        raw = self.channel_store.reveal_for_send(ch["id"])
                        sec = raw.get("secret") or {}
                        cfg = raw.get("config") or {}
                        bot_id = str(sec.get("bot_id") or "")
                        secret = str(sec.get("secret") or "")
                        if bot_id and secret:
                            await self.aibot_manager.ensure(
                                ch["id"],
                                bot_id=bot_id,
                                secret=secret,
                                ws_url=str(cfg.get("ws_url") or ""),
                            )
                    except Exception:
                        log.exception("aibot ensure failed for %s", ch.get("id"))
                # 停用/删除的渠道立即断开，不能当安全停止
                for cid in list(self.aibot_manager._clients.keys()):
                    if cid not in enabled_aibot_ids:
                        log.info("bg_aibot stopping disabled channel %s", cid)
                        try:
                            await self.aibot_manager.stop(cid)
                        except Exception:
                            log.exception("aibot stop failed for %s", cid)
            except Exception:
                log.exception("aibot bg loop failed")
            await asyncio.sleep(30)

    async def _bg_reconcile(self) -> None:
        while not self._stop.is_set():
            try:
                if self.cfg.get("alertmanager_url"):
                    try:
                        alerts = await self.alert_ingest.fetch_am_alerts(self.cfg["alertmanager_url"])
                        self.alert_ingest.reconcile(alerts, source_ok=True)
                        self.alert_ingest.last_status = "available"
                    except Exception as e:
                        log.warning("AM fetch failed: %s", e)
                        self.alert_ingest.last_status = "unavailable"
                        self.alert_ingest.reconcile([], source_ok=False)
                self.db.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES('worker_reconcile_last_ok', ?)",
                    (str(time.time()),),
                )
                # 周期收敛：恢复证据检查与阶段刷新
                for incident in self.db.query(
                    "SELECT id FROM incidents WHERE status='open' LIMIT 50"
                ):
                    self.incidents.reconcile(incident["id"], resolution_basis="periodic_reconcile")
            except Exception as e:
                log.warning("AM reconcile failed: %s", e)
            await asyncio.sleep(60)

    async def _bg_maintenance(self) -> None:
        """周期维护心跳。"""
        while not self._stop.is_set():
            try:
                self.db.execute(
                    "INSERT OR REPLACE INTO meta(key,value) VALUES('worker_maintenance_last_ok',?)",
                    (str(time.time()),),
                )
            except Exception:
                log.exception("maintenance heartbeat failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=15)
            except asyncio.TimeoutError:
                pass

    async def _bg_watchdog(self) -> None:
        """停滞工单巡检：无进展超过间隔即复核（证据门重踢）。"""
        while not self._stop.is_set():
            try:
                self.watchdog.sweep()
            except Exception:
                log.exception("watchdog sweep failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=60)
            except asyncio.TimeoutError:
                pass

    async def _bg_correlate(self) -> None:
        """同步 episode→Incident（孤儿修复）。

        正向转换已由各写入点内联调用 upsert_from_episode；
        本循环只做补偿（60s）：
        - incident_id='' 的 episode
        - episode=resolved 且对应 Incident 仍 open，且本 episode 无 hold 标记
        """
        while not self._stop.is_set():
            try:
                rows = self.db.query(
                    "SELECT e.* FROM alert_episodes e"
                    " LEFT JOIN incidents i ON i.id = e.incident_id"
                    " LEFT JOIN events h ON h.incident_id = e.incident_id"
                    "   AND h.type='alert_resolved_hold'"
                    "   AND h.payload_json LIKE '%' || e.id || '%'"
                    " WHERE e.source_state!='quarantine' AND e.source_health!='quarantine'"
                    " AND (e.incident_id=''"
                    "    OR (e.status='resolved' AND e.incident_id!=''"
                    "        AND (i.id IS NULL OR i.status='open') AND h.id IS NULL))"
                    " ORDER BY e.first_seen ASC"
                )
                processed = 0
                for r in rows:
                    if r["incident_id"] and not self.incidents.episode_is_current(r["incident_id"], dict(r)):
                        continue
                    # 与实时入站共用关联/恢复/通知入口；旧代不占本轮处理名额。
                    self.alert_ingest._sync_incident(r["id"])
                    processed += 1
                    if processed >= 30:
                        break
            except Exception:
                log.exception("correlate failed")
            await asyncio.sleep(60)


async def amain(config_path: str) -> None:
    cfg = load_config(config_path)
    setup_logging(cfg.get("log_level", "INFO"), cfg.get("log_file"))
    # 监控 required checks 从配置注入（发行版默认为空）
    try:
        from .health import apply_required_checks

        apply_required_checks(cfg.get("required_checks"))
        log.info(
            "monitor config loaded: required_assets=%d",
            len(cfg.get("required_checks") or {}),
        )
    except Exception as e:
        log.warning("apply monitor config failed: %s", e)
    lock = acquire_single_instance_lock(cfg.get("instance_lock") or "/tmp/ayana.lock")
    try:
        log.info("Ayana v%s starting", VERSION)
        app = App(cfg)
        await app.start()
    finally:
        try:
            if os.name != "nt":
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            lock.close()
        except Exception:
            pass


def _build_auth_for_ops(cfg: dict, db: Database) -> AuthService:
    """与 App 同一套 pepper 逻辑，供本地运维 CLI 使用。"""
    dedicated = str(cfg.get("web_auth_pepper") or "")
    onewbot = str(cfg.get("onewbot_token") or "")
    pepper = dedicated or onewbot
    legacy: list[str] = []
    if dedicated and onewbot and dedicated != onewbot:
        legacy = [onewbot]
    return AuthService(
        db,
        pepper=pepper,
        session_ttl=int(cfg.get("web_session_ttl_sec", 43200)),
        max_failed=int(cfg.get("web_max_failed_logins", 8)),
        lockout=int(cfg.get("web_lockout_sec", 900)),
        totp_key=cfg.get("totp_encrypt_key") or "",
        legacy_peppers=legacy,
    )


def _write_one_time_password(db: Database, password: str, filename: str) -> Path | None:
    """一次性口令文件：与 DB 同目录、O_EXCL、0600、拒符号链接。口令不进日志。"""
    try:
        db_path = Path(db.path).resolve()
        pw_path = db_path.parent / filename
        if pw_path.is_symlink() or pw_path.exists():
            log.warning("password file already exists or is a symlink, not overwritten: %s", pw_path)
            return None
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        fd = os.open(str(pw_path), flags, 0o600)
        try:
            os.write(fd, (password + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        return pw_path
    except Exception as e:
        log.warning("one-time password file was not written (%s)", type(e).__name__)
        return None


def _reset_admin_password(cfg: dict, username: str) -> int:
    """服务器本地管理员恢复：重置口令 + 强制改密 + 撤销全部会话。"""
    db = Database(cfg["db_path"])
    try:
        auth = _build_auth_for_ops(cfg, db)
        password = auth.reset_user_password(username)
        pw_path = _write_one_time_password(db, password, f"reset-{username}.password")
        if pw_path:
            print(f"OK: user '{username}' password reset; must_change_password=1; all sessions revoked.")
            print(f"One-time password written to: {pw_path} (mode 600). Login and change it, then delete the file.")
        else:
            print(f"OK: user '{username}' password reset; must_change_password=1; all sessions revoked.")
            print("WARNING: could not write one-time password file (exists?). Password was not printed.")
        return 0
    except Exception as e:
        print(f"ERROR: reset failed: {e}", file=sys.stderr)
        return 1
    finally:
        try:
            db.close()
        except Exception:
            pass


def cli() -> None:
    parser = argparse.ArgumentParser(prog="ayana")
    parser.add_argument("config", nargs="?", default=default_config_path())
    parser.add_argument(
        "--reset-admin-password",
        action="store_true",
        help="本地重置指定用户口令并强制下次登录改密（写入一次性口令文件，不打印口令）",
    )
    parser.add_argument(
        "--reset-admin-user",
        default="admin",
        help="与 --reset-admin-password 搭配：目标用户名（默认 admin）",
    )
    args = parser.parse_args()
    if args.reset_admin_password:
        cfg = load_config(args.config)
        setup_logging(cfg.get("log_level", "INFO"), None)
        sys.exit(_reset_admin_password(cfg, args.reset_admin_user))
    try:
        asyncio.run(amain(args.config))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    cli()
