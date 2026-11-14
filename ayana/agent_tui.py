"""Persistent native MiMo terminals and a session-scoped loopback proxy.

The browser owns an attach client, never the tmux pane or model task. The
native TUI does not receive the serve administrator credential. POSIX imports
are lazy so ordinary Windows unit tests can still import this module.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import inspect
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from typing import Any, Callable
from urllib.parse import quote

log = __import__("logging").getLogger("ayana.agent_tui")

LOCAL_ID = re.compile(r"sess_[A-Za-z0-9_-]{1,80}\Z")
REMOTE_ID = re.compile(r"ses_[A-Za-z0-9_-]{1,160}\Z")
MAX_INPUT = 16384
MAX_BODY = 131072
MAX_UPSTREAM_BYTES = 8 * 1024 * 1024
CONTROL_SECONDS = 60.0
TERMINAL_REPLY = re.compile(
    r"(?:\x1b\[(?:[?>]?[0-9;]*c|[0-9]+;[0-9]+R|[0-9;]+t|\?[0-9]+u|\?(?:1004|1016|2004|2026|2027|2031);[0-4]\$y)"
    r"|\x1b\](?:10|11);rgb:[0-9a-f/]+(?:\x07|\x1b\\))\Z", re.IGNORECASE)
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS agent_runtime_bindings (
 session_id TEXT PRIMARY KEY, remote_session_id TEXT NOT NULL DEFAULT '',
 runtime_id TEXT NOT NULL DEFAULT '', engine_pid INTEGER NOT NULL DEFAULT 0,
 engine_started_at TEXT NOT NULL DEFAULT '', tmux_name TEXT UNIQUE,
 pane_id TEXT NOT NULL DEFAULT '', pane_pid INTEGER NOT NULL DEFAULT 0,
 pane_started_at TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT 'idle',
 receipt_id TEXT NOT NULL DEFAULT '', receipt_status TEXT NOT NULL DEFAULT '',
 controller TEXT NOT NULL DEFAULT '', controller_connection_id TEXT NOT NULL DEFAULT '',
 control_token_hash TEXT NOT NULL DEFAULT '', control_expires_at REAL NOT NULL DEFAULT 0,
 last_capture TEXT NOT NULL DEFAULT '', released_at REAL NOT NULL DEFAULT 0,
 created_at REAL NOT NULL, updated_at REAL NOT NULL
);
"""


class AgentTuiError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _local_id(value: str) -> str:
    if not isinstance(value, str) or not LOCAL_ID.fullmatch(value):
        raise AgentTuiError("invalid_session")
    return value


def _remote_id(value: str) -> str:
    if not isinstance(value, str) or not REMOTE_ID.fullmatch(value):
        raise AgentTuiError("invalid_remote_session")
    return value


def _identity(pid: int) -> str:
    try:
        raw = Path(f"/proc/{int(pid)}/stat").read_text()
        return raw[raw.rfind(")") + 2:].split()[19]
    except (OSError, ValueError, IndexError):
        return ""


def _same_path(left: Any, right: Any) -> bool:
    # Config may name a directory through a symlink while managers store its
    # resolved form; runtime identity must survive both spellings.
    if not left or not right:
        return False
    try:
        return Path(str(left)).resolve() == Path(str(right)).resolve()
    except (OSError, RuntimeError, ValueError):
        return str(left) == str(right)


def _read_private(path: Path) -> dict:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 16384:
        raise AgentTuiError("unsafe_runtime_file")
    st = path.stat()
    if os.name == "posix" and (st.st_uid != os.geteuid() or st.st_mode & 0o077):
        raise AgentTuiError("unsafe_runtime_file")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        raise AgentTuiError("invalid_runtime_file") from None
    if not isinstance(value, dict):
        raise AgentTuiError("invalid_runtime_file")
    return value


def _private_directory(path: Path) -> None:
    if path.is_symlink():
        raise AgentTuiError("unsafe_runtime_directory")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == "posix":
        if path.stat().st_uid != os.geteuid():
            raise AgentTuiError("unsafe_runtime_directory")
        path.chmod(0o700)


def _atomic_private(path: Path, value: dict) -> None:
    import tempfile
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".runtime-", delete=False, mode="w", encoding="utf-8") as stream:
            temporary = Path(stream.name)
            if os.name == "posix":
                os.chmod(temporary, 0o600)
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class AgentTuiManager:
    def __init__(self, db: Any, serve_client_factory: Callable[[], Any], *,
                 mimo_bin: str = "/var/lib/ayana/.mimocode/bin/mimo",
                 workdir: str = "/var/lib/ayana/agent-workspace", home: str = "/var/lib/ayana",
                 state_dir: str = "/var/lib/ayana/tui", tmux_bin: str = "tmux",
                 proxy_host: str = "127.0.0.1", proxy_port: int = 6291,
                 runtime_resolver: Callable[[], dict] | None = None,
                 redactor: Callable[[str], str] | None = None,
                 redactor_factory: Callable[[], Callable[[str], str]] | None = None):
        if proxy_host not in ("127.0.0.1", "::1"):
            raise AgentTuiError("proxy_must_be_loopback")
        self.db = db
        self.serve_client_factory = serve_client_factory
        self.mimo_bin = str(mimo_bin)
        self.workdir = str(Path(workdir).resolve())
        self.home = str(Path(home).resolve())
        self.state_dir = Path(state_dir).resolve()
        self.tmux_bin = tmux_bin
        self.socket = self.state_dir / "tmux.sock"
        self.proxy_host = proxy_host
        self.proxy_port = int(proxy_port)
        self.runtime_resolver = runtime_resolver
        self.redactor = redactor
        self.redactor_factory = redactor_factory
        self._runner = None
        self._http = None
        self._tokens: dict[str, str] = {}
        self._ensure_lock = asyncio.Lock()
        self._connections: dict[str, dict] = {}
        self._activity: dict[str, float] = {}

    @property
    def proxy_url(self) -> str:
        host = "[::1]" if self.proxy_host == "::1" else self.proxy_host
        return f"http://{host}:{self.proxy_port}"

    def ensure_schema(self) -> None:
        # The production migration owns the version. This also supports isolated
        # module fixtures without replacing any existing history or binding.
        with self.db.tx() as conn:
            conn.execute(SCHEMA_SQL.strip().rstrip(";"))

    def _file(self, session_id: str) -> Path:
        name = hashlib.sha256(_local_id(session_id).encode()).hexdigest()
        return self.state_dir / "secrets" / (name + ".json")

    def _binding(self, session_id: str) -> dict | None:
        row = self.db.query_one("SELECT * FROM agent_runtime_bindings WHERE session_id=?", (_local_id(session_id),))
        return dict(row) if row else None

    def _session(self, session_id: str) -> dict:
        row = self.db.query_one("SELECT * FROM duty_sessions WHERE id=?", (_local_id(session_id),))
        if not row:
            raise AgentTuiError("session_not_found")
        return dict(row)

    def _runtime(self) -> dict:
        if self.runtime_resolver is None:
            raise AgentTuiError("provider_not_verified")
        try:
            value = self.runtime_resolver()
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except Exception:
            raise AgentTuiError("provider_not_verified") from None

    def _agent_name(self) -> str:
        from .mimo_session import MANAGED_AGENT, READONLY_AGENT
        return MANAGED_AGENT if self._runtime().get("managed_context") else READONLY_AGENT

    def engine_signature(self) -> dict:
        runtime=self._runtime()
        path=runtime.get("runtime_attestation_path")
        if not path:
            # Isolated protocol fixtures have no POSIX process attestation.
            return {"fixture_endpoint":self.serve_client_factory().base_url}
        data=_read_private(Path(path))
        if (not data.get("owner_start") or _identity(data.get("owner_pid",0))!=data["owner_start"]
                or not _same_path(data.get("home"), self.home) or not _same_path(data.get("workdir"), self.workdir)):
            raise AgentTuiError("runtime_binding_changed")
        return {key:data.get(key) for key in ("owner_pid","owner_start","config_digest")}

    def require_live_controller(self,sid,expected=None):
        binding=self._binding(sid) or {}
        if not binding.get("controller") or not binding.get("controller_connection_id") or float(binding.get("control_expires_at") or 0)<=time.time():
            raise AgentTuiError("control_required")
        identity=(binding["controller"],binding["controller_connection_id"])
        if expected is not None and identity!=expected:
            raise AgentTuiError("control_changed")
        return identity

    async def recover_session(self,sid,payload=None):
        from .native_turns import NativeTurns
        self.require_live_controller(sid)
        try:return await NativeTurns(self.db).recover(self,sid,payload)
        except Exception as error:
            raise AgentTuiError(getattr(error,"code","recovery_unconfirmed")) from error

    def _token(self, session_id: str, remote_id: str, *, start_home: bool = False) -> str:
        _private_directory(self.state_dir)
        _private_directory(self.state_dir / "secrets")
        path = self._file(session_id)
        if path.exists():
            config = _read_private(path)
            if config.get("session_id") != session_id or config.get("remote_id") != remote_id:
                raise AgentTuiError("runtime_binding_changed")
            token = config.get("token")
            if not isinstance(token, str) or len(token) < 32:
                raise AgentTuiError("invalid_runtime_file")
        else:
            token = secrets.token_urlsafe(40)
        _atomic_private(path, {"session_id": session_id, "remote_id": remote_id, "token": token,
                              "mimo_bin": self.mimo_bin, "directory": self.workdir, "home": self.home,
                              "proxy_url": self.proxy_url, "start_home": start_home})
        self._tokens[hashlib.sha256(token.encode()).hexdigest()] = session_id
        return token

    async def start(self) -> None:
        from aiohttp import ClientSession, ClientTimeout, web
        if self._runner is not None:
            return
        self.ensure_schema()
        _private_directory(self.state_dir)
        _private_directory(self.state_dir / "secrets")
        for path in (self.state_dir / "secrets").glob("*.json"):
            try:
                config = _read_private(path)
                sid = _local_id(config.get("session_id"))
                token = config.get("token", "")
                if isinstance(token, str) and len(token) >= 32:
                    self._tokens[hashlib.sha256(token.encode()).hexdigest()] = sid
            except AgentTuiError:
                continue
        self._http = ClientSession(timeout=ClientTimeout(total=None, sock_connect=5, sock_read=None), trust_env=False)
        app = web.Application(client_max_size=MAX_BODY)
        app.router.add_route("*", "/{path:.*}", self.proxy_request)
        self._runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.proxy_host, self.proxy_port)
        try:
            await site.start()
            if self.proxy_port == 0:
                self.proxy_port = site._server.sockets[0].getsockname()[1]
        except Exception:
            await self.stop()
            raise

    async def stop(self) -> None:
        # The proxy may restart with Ayana; tmux and model ownership belong to
        # the independent runtime unit and are deliberately not stopped here.
        # Close upstream SSE before waiting for downstream handlers; otherwise
        # an attached native client can keep Web shutdown waiting indefinitely.
        if self._http is not None:
            await self._http.close()
            self._http = None
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    def _tmux(self, *arguments: str, timeout: float = 8.0) -> subprocess.CompletedProcess:
        try:
            return subprocess.run([self.tmux_bin, "-S", str(self.socket), *map(str, arguments)],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        except FileNotFoundError:
            raise AgentTuiError("tmux_not_installed") from None
        except (OSError, subprocess.TimeoutExpired):
            raise AgentTuiError("tmux_unavailable") from None

    async def bootstrap_tmux(self) -> None:
        """Only the independent runtime daemon calls this, never a WS route."""
        if os.name != "posix":
            raise AgentTuiError("posix_required")
        _private_directory(self.state_dir)
        result = await asyncio.to_thread(self._tmux, "list-sessions")
        if result.returncode:
            result = await asyncio.to_thread(self._tmux, "-f", "/dev/null", "new-session", "-d",
                                            "-s", "ayana-runtime-anchor", "-x", "120", "-y", "36", "/bin/sleep", "infinity")
            if result.returncode:
                raise AgentTuiError("tmux_start_failed")
        for command in (
            ("set-option", "-g", "prefix", "None"), ("set-option", "-g", "prefix2", "None"),
            ("unbind-key", "-a"), ("unbind-key", "-a", "-T", "root"),
            ("set-option", "-g", "status", "off"), ("set-option", "-g", "mouse", "off"),
            ("set-option", "-g", "destroy-unattached", "off"), ("set-option", "-g", "exit-empty", "off"),
            ("set-option", "-g", "remain-on-exit", "on"), ("set-option", "-g", "allow-rename", "off"),
            ("set-option", "-g", "update-environment", ""),
            # OSC52 copy is handled by the browser as an explicit local offer.
            # No general DCS passthrough or local clipboard reads are enabled.
            ("set-option", "-g", "set-clipboard", "on"),
            # tmux 3.3a segfaults on new-session after `window-size manual`;
            # attach-time TIOCSWINSZ still resizes the pane.
        ):
            configured = await asyncio.to_thread(self._tmux, *command)
            # Hardening is idempotent: unbind on an already-clean server and
            # repeat set-option must not block the first operator attach.
            if configured.returncode and command[0] == "set-option":
                raise AgentTuiError("tmux_hardening_failed")
        if self.socket.exists() and not self.socket.is_symlink():
            self.socket.chmod(0o600)

    async def _pane(self, name: str) -> dict | None:
        result = await asyncio.to_thread(self._tmux, "display-message", "-p", "-t", name,
                                        "#{pane_id}\t#{pane_pid}\t#{pane_dead}")
        if result.returncode:
            return None
        try:
            pane, pid, dead = result.stdout.strip().split("\t")
            if not re.fullmatch(r"%\d+", pane):
                return None
            return {"pane_id": pane, "pane_pid": int(pid), "pane_dead": dead == "1", "pane_started_at": _identity(int(pid))}
        except (ValueError, IndexError):
            return None

    async def ensure(self, session_id: str, remote_id: str) -> dict:
        session_id = _local_id(session_id)
        remote_id = _remote_id(remote_id)
        if self._session(session_id).get("deleted_at"):
            raise AgentTuiError("session_deleted")
        if os.name != "posix":
            raise AgentTuiError("posix_required")
        async with self._ensure_lock:
            sess = self._session(session_id)
            if sess.get("deleted_at"):
                raise AgentTuiError("session_deleted")
            if sess.get("remote_session_id") != remote_id:
                raise AgentTuiError("runtime_binding_changed")
            server = await asyncio.to_thread(self._tmux, "list-sessions")
            if server.returncode:
                raise AgentTuiError("tmux_runtime_not_started")
            name = "ayana-" + hashlib.sha256(session_id.encode()).hexdigest()[:24]
            existing = self._binding(session_id)
            if existing and existing.get("remote_session_id") not in ("", remote_id):
                raise AgentTuiError("runtime_binding_changed")
            runtime = self._runtime()
            attestation = _read_private(Path(runtime.get("runtime_attestation_path") or self.state_dir.parent / "attestation.json"))
            engine_pid = attestation.get("owner_pid")
            engine_start = attestation.get("owner_start")
            if (type(engine_pid) is not int or not engine_start or _identity(engine_pid) != engine_start
                    or not _same_path(attestation.get("workdir"), self.workdir)
                    or not _same_path(attestation.get("home"), self.home)):
                raise AgentTuiError("runtime_binding_changed")
            client = self.serve_client_factory()
            client._admit()
            start_home = sess.get("origin") == "manual" and not await client.messages(remote_id, limit=1)
            # Native bootstrap may reach the independent proxy immediately.
            # Publish the immutable RID scope before the pane can make requests.
            t = time.time()
            self.db.execute(
                "INSERT INTO agent_runtime_bindings(session_id,remote_session_id,engine_pid,engine_started_at,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?) ON CONFLICT(session_id) DO UPDATE SET remote_session_id=excluded.remote_session_id,"
                "engine_pid=excluded.engine_pid,engine_started_at=excluded.engine_started_at,updated_at=excluded.updated_at",
                (session_id, remote_id, engine_pid, engine_start, t, t))
            self._token(session_id, remote_id, start_home=start_home)
            pane = await self._pane(name)
            if pane and pane["pane_dead"]:
                # A dead attach client is not a dead model task: serve still
                # owns the remote session. Drop the viewport and reattach.
                await asyncio.to_thread(self._tmux, "kill-session", "-t", name)
                pane = None
            if pane and existing and existing.get("pane_started_at") and (
                int(existing.get("pane_pid") or 0) != pane["pane_pid"] or str(existing["pane_started_at"]) != pane["pane_started_at"]
            ):
                await asyncio.to_thread(self._tmux, "kill-session", "-t", name)
                pane = None
            if not pane:
                package_root = str(Path(__file__).resolve().parents[1])
                env_prefix = "PYTHONPATH=" + package_root + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else "")
                created = await asyncio.to_thread(self._tmux, "new-session", "-d", "-s", name, "-x", "120", "-y", "36", "-c", package_root,
                                        "/usr/bin/env", env_prefix, sys.executable, "-m", "ayana.agent_tui", "launch",
                                        "--state-dir", str(self.state_dir), "--session", session_id)
                await asyncio.sleep(0.35)
                pane = await self._pane(name)
                if not pane or pane["pane_dead"]:
                    capture = await asyncio.to_thread(self._tmux, "capture-pane", "-p", "-t", name)
                    detail = ((created.stderr or created.stdout or "") + " " + (capture.stdout or capture.stderr or "")).strip().replace("\n", " ")[:200]
                    log.warning("agent_tui pane start failed sid=%s rc=%s detail=%s", session_id, created.returncode, detail)
                    raise AgentTuiError("tui_start_failed")
            runtime_id = hashlib.sha256((str(self.socket) + ":" + pane["pane_started_at"]).encode()).hexdigest()[:24]
            t = time.time()
            with self.db.tx() as conn:
                conn.execute(
                    "INSERT INTO agent_runtime_bindings(session_id,remote_session_id,runtime_id,engine_pid,engine_started_at,tmux_name,pane_id,pane_pid,pane_started_at,created_at,updated_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(session_id) DO UPDATE SET remote_session_id=excluded.remote_session_id,"
                    "engine_pid=excluded.engine_pid,engine_started_at=excluded.engine_started_at,"
                    "runtime_id=excluded.runtime_id,tmux_name=excluded.tmux_name,pane_id=excluded.pane_id,pane_pid=excluded.pane_pid,"
                    "pane_started_at=excluded.pane_started_at,updated_at=excluded.updated_at",
                    (session_id, remote_id, runtime_id, engine_pid, engine_start, name, pane["pane_id"], pane["pane_pid"], pane["pane_started_at"], t, t))
            self._activity[session_id] = time.time()
            return self._public_binding(self._binding(session_id) or {})

    @staticmethod
    def public_binding(binding: dict) -> dict:
        allowed = ("session_id", "remote_session_id", "runtime_id", "engine_pid", "engine_started_at", "tmux_name", "pane_id",
                   "pane_pid", "pane_started_at", "state", "receipt_id", "receipt_status", "controller", "control_expires_at")
        return {key: binding.get(key) for key in allowed}

    def _public_binding(self, binding: dict) -> dict:
        result = self.public_binding(binding)
        if binding.get("session_id"):
            from .agent_authority import resolve_authority
            result["effective_permissions"] = resolve_authority(self.db, binding["session_id"])
        return result

    async def status(self, session_id: str) -> dict:
        binding = self._binding(session_id)
        if not binding:
            return {"ok": True, "attached": False, "binding": None, "released_at": 0, "last_capture": ""}
        pane = await self._pane(binding.get("tmux_name") or "__absent__")
        alive = bool(pane and not pane["pane_dead"] and pane["pane_pid"] == int(binding.get("pane_pid") or 0)
                     and pane["pane_started_at"] == str(binding.get("pane_started_at") or ""))
        return {"ok": True, "attached": alive, "binding": self._public_binding(binding),
                "released_at": float(binding.get("released_at") or 0), "last_capture": str(binding.get("last_capture") or "")}

    def _touch(self, session_id: str) -> None:
        self._activity[session_id] = time.time()

    async def release_viewport(self, session_id: str, reason: str, *, idle_seconds: float = 0.0) -> bool:
        """Free one viewport (tmux pane and its attach client), keeping the remote session.

        The shared MiMo engine is never touched; the binding keeps
        remote_session_id so ensure() can reattach on demand. idle_seconds>0
        re-validates quietness inside the ensure lock so a fresh connect wins.
        """
        async with self._ensure_lock:
            binding = self._binding(session_id)
            name = (binding or {}).get("tmux_name") or ""
            if not name:
                return False
            if idle_seconds > 0:
                if any(c.get("session_id") == session_id for c in self._connections.values()):
                    return False
                last = max(float(binding.get("updated_at") or 0),
                           float(self._session(session_id).get("last_activity_at") or 0),
                           self._activity.get(session_id, 0.0))
                if time.time() - last < idle_seconds:
                    return False
            capture = ""
            pane = await self._pane(name)
            if pane:
                try:
                    cap = await asyncio.to_thread(self._tmux, "capture-pane", "-p", "-t", name)
                    capture = (getattr(cap, "stdout", "") or "")[-20000:]
                except Exception:  # noqa: BLE001 - a snapshot must not block release
                    capture = ""
                result = await asyncio.to_thread(self._tmux, "kill-session", "-t", name)
                if result.returncode and await self._pane(name):
                    return False
            t = time.time()
            self.db.execute(
                "UPDATE agent_runtime_bindings SET tmux_name=NULL,pane_id='',pane_pid=0,pane_started_at='',"
                "last_capture=?,released_at=?,updated_at=? WHERE session_id=? AND tmux_name=?",
                (capture, t, t, session_id, name))
            self._activity.pop(session_id, None)
            self.db.audit("system", "native_viewport_gc", "agent_viewport_released",
                          detail={"session_id": session_id, "reason": reason, "shared_engine_preserved": True},
                          channel="agent")
            return True

    async def reap_deleted_viewports(self):
        """A deleted session's viewport dies with it; the shared MiMo engine stays."""
        from .duty_session import DutySessionManager
        duty = DutySessionManager(self.db)
        rows = self.db.query(
            "SELECT b.session_id,b.tmux_name FROM agent_runtime_bindings b JOIN duty_sessions d ON d.id=b.session_id"
            " WHERE d.deleted_at>0 AND b.tmux_name IS NOT NULL AND b.tmux_name<>'' LIMIT 20")
        for raw in rows:
            sid = raw["session_id"]
            try:
                if duty.deletion_blockers(sid):
                    continue
                await self.release_viewport(sid, "session_deleted")
            except Exception as e:  # noqa: BLE001 - one bad row must not stall the rest
                log.warning("reap deleted viewport failed sid=%s: %s", sid, e)

    async def release_idle_viewports(self, idle_seconds: float = 120.0) -> list[str]:
        """Attach memory is leased: quiet viewports release after idle_seconds."""
        released: list[str] = []
        now = time.time()
        rows = self.db.query(
            "SELECT b.session_id,b.updated_at,b.control_expires_at,d.deleted_at,d.last_activity_at"
            " FROM agent_runtime_bindings b JOIN duty_sessions d ON d.id=b.session_id"
            " WHERE b.tmux_name IS NOT NULL AND b.tmux_name<>'' AND d.deleted_at=0 LIMIT 40")
        for raw in rows:
            sid = raw["session_id"]
            try:
                # 展示回收与业务悬挂解耦：恢复悬挂、写台账未核销等不阻止回收
                # （引擎与 remote 绑定保留，可随时重挂）。仅人类接管、在连窗口和
                # 真正活跃的执行（运行中回执 / 派发中提交）继续拦截。
                if float(raw["control_expires_at"] or 0) > now:
                    continue
                if any(c.get("session_id") == sid for c in self._connections.values()):
                    continue
                if self.db.query_one(
                    "SELECT 1 FROM agent_runtime_receipts WHERE session_id=?"
                    " AND status IN ('accepted','pending','queued','running') LIMIT 1", (sid,)):
                    continue
                if self.db.query_one(
                    "SELECT 1 FROM agent_native_submissions WHERE session_id=?"
                    " AND state='submitting' LIMIT 1", (sid,)):
                    continue
                live = self.db.query_one(
                    "SELECT receipt_status FROM agent_runtime_bindings WHERE session_id=?", (sid,))
                if live and (live["receipt_status"] or "") in ("accepted", "pending", "queued", "running"):
                    continue
                last = max(float(raw["updated_at"] or 0), float(raw["last_activity_at"] or 0), self._activity.get(sid, 0.0))
                if now - last < idle_seconds:
                    continue
                if await self.release_viewport(sid, "idle_timeout", idle_seconds=idle_seconds):
                    released.append(sid)
            except Exception as e:  # noqa: BLE001
                log.warning("idle viewport release failed sid=%s: %s", sid, e)
        return released

    def acquire_control(self, session_id: str, username: str, connection_id: str) -> dict:
        session_id = _local_id(session_id)
        connection = self._connections.get(connection_id)
        if not connection or connection["session_id"] != session_id or connection["username"] != username:
            raise AgentTuiError("connection_not_found")
        t = time.time()
        with self.db.tx() as conn:
            if not conn.in_transaction: conn.execute("BEGIN IMMEDIATE")
            if not conn.execute("SELECT 1 FROM agent_runtime_bindings WHERE session_id=?", (session_id,)).fetchone():
                raise AgentTuiError("binding_missing")
            from .agent_authority import resolve_authority
            authority = resolve_authority(self.db, session_id, conn=conn)
            cursor = conn.execute(
                "UPDATE agent_runtime_bindings SET controller=?,controller_connection_id=?,control_expires_at=?,updated_at=?,override_access_mode=?,override_approval_mode=?"
                " WHERE session_id=? AND (control_expires_at<=? OR controller_connection_id=?)",
                (username, connection_id, t + CONTROL_SECONDS, t, authority["access_mode"], authority["approval_mode"], session_id, t, connection_id))
            if cursor.rowcount != 1:
                raise AgentTuiError("control_in_use")
            conn.execute("UPDATE duty_sessions SET authority_revision=authority_revision+1 WHERE id=?", (session_id,))
        self._touch(session_id)
        self.db.audit("web_user", username, "agent_tui_control_acquired",
                      detail={"session_id": session_id, "connection_id": connection_id}, channel="web")
        return {"ok": True, "connection_id": connection_id, "expires_at": t + CONTROL_SECONDS,
                "effective_permissions": resolve_authority(self.db, session_id)}

    def change_permissions(self, session_id: str, username: str, connection_id: str, *,
                           access_mode=None, approval_mode=None, expected_revision=None) -> dict:
        from .agent_authority import resolve_authority
        session_id = _local_id(session_id)
        if (access_mode is not None and access_mode not in ("readonly", "readwrite")) or (approval_mode is not None and approval_mode not in ("manual", "automatic")):
            raise AgentTuiError("invalid_permissions")
        with self.db.tx() as conn:
            if not conn.in_transaction: conn.execute("BEGIN IMMEDIATE")
            old = resolve_authority(self.db, session_id, conn=conn)
            row = conn.execute("SELECT * FROM agent_runtime_bindings WHERE session_id=?", (session_id,)).fetchone()
            if not old["controller_active"] or row["controller"] != username or row["controller_connection_id"] != connection_id:
                raise AgentTuiError("control_required")
            if type(expected_revision) is not int or old["revision"] != expected_revision:
                raise AgentTuiError("permissions_changed")
            conn.execute("UPDATE agent_runtime_bindings SET override_access_mode=?,override_approval_mode=?,updated_at=? WHERE session_id=?",
                         (access_mode or old["access_mode"], approval_mode or old["approval_mode"], time.time(), session_id))
            conn.execute("UPDATE duty_sessions SET authority_revision=authority_revision+1 WHERE id=?", (session_id,))
            new = resolve_authority(self.db, session_id, conn=conn)
            self.db.audit("web_user", username, "agent_permissions_changed", detail={"session_id":session_id,"connection_id":connection_id,"before":old,"after":new}, channel="web")
        return {"ok":True,"effective_permissions":new}

    def release_control(self, session_id: str, username: str, connection_id: str = "") -> dict:
        session_id = _local_id(session_id)
        with self.db.tx() as conn:
            cursor = conn.execute(
                "UPDATE agent_runtime_bindings SET controller='',controller_connection_id='',control_expires_at=0,override_access_mode='',override_approval_mode='',updated_at=?"
                " WHERE session_id=? AND controller=? AND controller_connection_id=?",
                (time.time(), session_id, username, connection_id))
            if cursor.rowcount:
                conn.execute("UPDATE duty_sessions SET authority_revision=authority_revision+1 WHERE id=?", (session_id,))
                self.db.audit("web_user", username, "agent_permissions_restored", detail={"session_id":session_id,"connection_id":connection_id,"reason":"release_or_disconnect"}, channel="web")
        from .agent_authority import resolve_authority
        return {"ok": True, "released": cursor.rowcount == 1,"effective_permissions":resolve_authority(self.db, session_id)}

    def _has_control(self, session_id: str, username: str, connection_id: str, *, renew: bool = False) -> bool:
        t = time.time()
        from .agent_authority import reset_controls
        reset_controls(self.db, reason="lease_expired", session_id=session_id, expired_only=True)
        binding = self._binding(session_id)
        allowed = bool(binding and binding.get("controller") == username and binding.get("controller_connection_id") == connection_id
                       and float(binding.get("control_expires_at") or 0) > t)
        if allowed and renew:
            self.db.execute("UPDATE agent_runtime_bindings SET control_expires_at=?,updated_at=? WHERE session_id=? AND controller_connection_id=?",
                            (t + CONTROL_SECONDS, t, session_id, connection_id))
        return allowed

    def _proxy_scope(self, request) -> tuple[str, dict]:
        try:
            scheme, encoded = request.headers.get("Authorization", "").split(" ", 1)
            if scheme.lower() != "basic":
                raise ValueError()
            decoded = base64.b64decode(encoded, validate=True).decode()
            username, token = decoded.split(":", 1)
        except (ValueError, UnicodeError):
            raise AgentTuiError("unauthorized") from None
        # The proxy and Web may be separate processes. A new pane's credential
        # is resolved from its private SID file, never from a stale token cache.
        sid = username if LOCAL_ID.fullmatch(username) else self._tokens.get(hashlib.sha256(token.encode()).hexdigest())
        if not sid:
            raise AgentTuiError("unauthorized")
        try:
            config = _read_private(self._file(sid))
        except AgentTuiError:
            raise AgentTuiError("unauthorized") from None
        if not hmac.compare_digest(str(config.get("token") or ""), token):
            raise AgentTuiError("unauthorized")
        session = self._session(sid)
        binding = self._binding(sid)
        if not binding or session.get("remote_session_id") != binding.get("remote_session_id") or config.get("remote_id") != binding.get("remote_session_id"):
            raise AgentTuiError("runtime_binding_changed")
        return sid, binding

    def _sanitize(self, value):
        try:
            redact = self.redactor_factory() if self.redactor_factory else self.redactor
            if self.redactor_factory and not callable(redact):
                raise ValueError("invalid_redactor")
        except Exception:
            raise AgentTuiError("redaction_unavailable") from None
        def clean(item):
            if isinstance(item, str):
                if redact:
                    try:
                        return redact(item)
                    except Exception:
                        raise AgentTuiError("redaction_unavailable") from None
                return re.sub(r"(?i)(Bearer\s+)\S+", r"\1[redacted]", item)
            if isinstance(item, list):
                return [clean(child) for child in item]
            if isinstance(item, dict):
                return {key: ("[redacted]" if re.search(r"(?i)(api[_-]?key|password|authorization|secret|token|private[_-]?key)$|^(key|auth)$", str(key))
                              else clean(child)) for key, child in item.items()}
            return item
        return clean(value)

    async def proxy_request(self, request):
        from aiohttp import web
        try:
            sid, binding = self._proxy_scope(request)
            remote = _remote_id(binding["remote_session_id"])
            path = "/" + request.match_info.get("path", "").strip("/")
            method = request.method.upper()
            relative = path[len("/session/" + remote):] if path.startswith("/session/" + remote + "/") or path == "/session/" + remote else None
            if method in ("GET", "HEAD"):
                if path in ("/event", "/global/event"):
                    return await self._proxy_events(request, remote, envelope=path == "/global/event")
                if path in ("/permission", "/question", "/command", "/file/status", "/lsp", "/formatter", "/project"):
                    return web.json_response([])
                if path == "/path":
                    return web.json_response({"home": self.home, "directory": self.workdir, "worktree": self.workdir})
                if path == "/config":
                    return web.json_response({"permission": {"*": "deny"}, "agent": {},
                                              "default_agent": self._agent_name()})
                if path == "/agent":
                    agents = await self._upstream("GET", path)
                    return web.json_response(self._sanitize([a for a in agents if a.get("name") == self._agent_name()]))
                if path in ("/provider/auth", "/experimental/resource"):
                    return web.json_response({})
                if path in ("/experimental/workspace", "/experimental/workspace/status", "/skill"):
                    return web.json_response([])
                if path in ("/permission/skip-all", "/permission/auto-approve-delete", "/question/never-ask"):
                    return web.json_response(False)
                if path == "/permission/ask-timeout":
                    return web.json_response(None)
                if path == "/experimental/console":
                    return web.json_response({"consoleManagedProviders": [], "switchableOrgCount": 0})
                if path == "/session":
                    info = await self._upstream("GET", "/session/" + remote)
                    return web.json_response([self._sanitize(info)] if isinstance(info, dict) else [])
                if path == "/session/status":
                    info = await self._upstream("GET", path)
                    return web.json_response({remote: self._sanitize(info[remote])} if isinstance(info, dict) and remote in info else {})
                if path in ("/provider", "/config/providers", "/mcp", "/vcs", "/project/current", "/global/health"):
                    return web.json_response(self._sanitize(await self._upstream(method, path)))
                if relative is not None and (relative == "" or re.fullmatch(r"/(?:message(?:/[A-Za-z0-9_-]+)?|receipt/[A-Za-z0-9_-]+|children|todo|diff|actors|task|recovery)", relative)):
                    query = dict(request.query)
                    if relative.startswith("/message") and "limit" not in query:
                        query["limit"] = "200"
                    return web.json_response(self._sanitize(await self._upstream(method, path, query=query)))
                raise AgentTuiError("tui_route_forbidden")
            if method == "POST" and relative == "/predict":
                # Native automatic input suggestions are optional. Do not spend
                # model quota or create an untracked turn for a viewer.
                return web.Response(status=204)
            if method == "POST" and relative is not None and (relative=="/resume" or re.fullmatch(r"/turn/[A-Za-z0-9_-]+/resume",relative)):
                self.require_live_controller(sid)
                raw=await request.read()
                body=json.loads(raw) if raw else {}
                if not isinstance(body,dict):raise AgentTuiError("invalid_recovery")
                if relative.startswith("/turn/"):
                    selected=relative.split("/")[2]
                    if body.get("assistantMessageID",selected)!=selected:raise AgentTuiError("recovery_candidate_mismatch")
                    body={**body,"assistantMessageID":selected}
                result=await self.recover_session(sid,body)
                # MiMo's native TUI expects exactly the native 202 empty body.
                return web.Response(status=202) if result.get("ok") else web.json_response(result,status=409)
            if method == "POST" and path == "/session":
                # Native welcome page creates its first session on Enter. Bind
                # that navigation to the RID already reserved by Ayana.
                if self._session(sid).get("status") != "open":
                    raise AgentTuiError("session_archived")
                if not binding.get("controller_connection_id") or float(binding.get("control_expires_at") or 0) <= time.time():
                    raise AgentTuiError("control_required")
                raw = await request.read()
                data = json.loads(raw) if raw else {}
                if not isinstance(data, dict) or any(key not in ("title", "titleLocale", "directory") for key in data):
                    raise AgentTuiError("tui_route_forbidden")
                if await self.serve_client_factory().messages(remote, limit=1):
                    raise AgentTuiError("native_turn_pending")
                return web.json_response(self._sanitize(await self._upstream("GET", "/session/" + remote)))
            if method == "POST" and relative in ("/prompt_async", "/abort"):
                session = self._session(sid)
                if session.get("status") != "open":
                    raise AgentTuiError("session_archived")
                if not binding.get("controller_connection_id") or float(binding.get("control_expires_at") or 0) <= time.time():
                    raise AgentTuiError("control_required")
                runtime = self._runtime()
                body = {} if relative == "/abort" else await request.json()
                if not isinstance(body, dict):
                    raise AgentTuiError("invalid_prompt")
                if relative != "/abort":
                    parts = body.get("parts")
                    if not isinstance(parts, list) or not parts or len(parts) > 20:
                        raise AgentTuiError("invalid_prompt")
                    if any(not isinstance(part, dict) or part.get("type") != "text" or not isinstance(part.get("text"), str) for part in parts):
                        raise AgentTuiError("text_only_prompt")
                    if not any(part["text"].strip() for part in parts):
                        raise AgentTuiError("invalid_prompt")
                    if sum(len(part["text"]) for part in parts) > 20000:
                        raise AgentTuiError("prompt_too_large")
                    from .mimo_serve import native_id
                    message_id = body.get("messageID")
                    if message_id is not None:
                        native_id(message_id)
                    cleaned = []
                    for part in parts:
                        item = {"type": "text", "text": part["text"]}
                        if part.get("id") is not None:
                            native_id(part["id"])
                            item["id"] = part["id"]
                        cleaned.append(item)
                    body = {"parts": cleaned, "agent": self._agent_name()}
                    if message_id:
                        body["messageID"] = message_id
                    model = str(runtime.get("model") or "")
                    if model:
                        provider, sep, model_id = model.partition("/")
                        if not sep or not provider or not model_id:
                            raise AgentTuiError("provider_not_verified")
                        body["model"] = {"providerID": provider, "modelID": model_id}
                if relative == "/abort":
                    from .duty_session import DutySessionManager
                    duty=DutySessionManager(self.db)
                    duty.pause_session(sid,actor=binding.get("controller") or "operator",reason="user_stop")
                    duty.interrupt_business_work(sid,actor=binding.get("controller") or "operator")
                    status, payload = await self._upstream(method, path, body=body, with_status=True)
                else:
                    status, payload = await self._submit_prompt(sid, remote, path, body)
                self.db.audit("web_user", binding.get("controller") or "", "agent_tui_prompt" if relative != "/abort" else "agent_tui_abort",
                              detail={"session_id": sid}, channel="web")
                return web.Response(status=204) if status == 204 else web.json_response(self._sanitize(payload), status=status)
            raise AgentTuiError("tui_route_forbidden")
        except AgentTuiError as error:
            log.warning("native TUI request rejected code=%s method=%s", error.code, request.method)
            status = 401 if error.code == "unauthorized" else 409 if error.code in ("control_required", "runtime_binding_changed", "session_turn_busy", "native_turn_pending", "native_turn_unknown", "business_task_running","session_paused","submission_unconfirmed","native_submission_pending","recovery_running","no_recovery_candidate") else 403
            return web.json_response({"name": "AyanaTuiRestricted", "data": {"message": error.code}}, status=status)
        except Exception as error:
            log.warning("native TUI protocol failure error=%s method=%s", type(error).__name__, request.method)
            return web.json_response({"name": "AyanaTuiUnavailable", "data": {"message": "native_backend_unavailable"}}, status=502)

    async def _upstream(self, method, path, *, body=None, query=None, with_status=False):
        from aiohttp import ClientTimeout
        if self._http is None:
            raise AgentTuiError("proxy_not_started")
        client = self.serve_client_factory()
        headers = client._headers({"x-mimocode-directory": quote(self.workdir, safe="")})
        params = dict(query or {})
        params["directory"] = self.workdir
        async with self._http.request(method, client.base_url + path, json=body, params=params, headers=headers,
                                      allow_redirects=False, timeout=ClientTimeout(total=20)) as response:
            if response.status >= 300:
                raise AgentTuiError("native_http_" + str(response.status))
            if response.status == 204:
                return (204, {}) if with_status else {}
            try:
                raw = await response.content.readexactly(MAX_UPSTREAM_BYTES + 1)
            except asyncio.IncompleteReadError as error:
                raw = error.partial
            if len(raw) > MAX_UPSTREAM_BYTES:
                raise AgentTuiError("native_response_too_large")
            payload = json.loads(raw) if raw else {}
            return (response.status, payload) if with_status else payload

    async def _submit_prompt(self, sid: str, remote: str, path: str, body: dict, *, origin: str = "tui") -> tuple[int, dict]:
        from .native_turns import NativeTurns
        turns=NativeTurns(self.db)
        try:
            self.require_live_controller(sid)
            return await turns.prompt(self,sid,remote,path,body,origin=origin)
        except Exception as error:
            code=getattr(error,"code","native_backend_unavailable")
            turns.ack(sid,state=turns.duty.task_info(sid)["task_state"],message=str(error),error=code)
            raise AgentTuiError(code) from error

    @staticmethod
    def _event_matches(value: dict, remote: str) -> bool:
        found = []
        def visit(item):
            if isinstance(item, dict):
                for key, child in item.items():
                    if key in ("sessionID", "sessionId", "session_id") and isinstance(child, str):
                        found.append(child)
                    elif isinstance(child, (dict, list)):
                        visit(child)
            elif isinstance(item, list):
                for child in item:
                    visit(child)
        visit(value)
        if value.get("type") in ("session.created", "session.updated", "session.deleted"):
            info = (value.get("properties") or {}).get("info") or {}
            if isinstance(info, dict) and isinstance(info.get("id"), str):
                found.append(info["id"])
        if not found:
            return value.get("type") in ("server.connected", "server.heartbeat")
        return all(item == remote for item in found)

    async def _proxy_events(self, request, remote, *, envelope: bool = False):
        from aiohttp import web, ClientTimeout, ClientError
        client = self.serve_client_factory()
        headers = client._headers({"Accept": "text/event-stream", "x-mimocode-directory": quote(self.workdir, safe="")})
        async with self._http.get(client.base_url + "/event", params={"directory": self.workdir}, headers=headers,
                                  allow_redirects=False, timeout=ClientTimeout(total=None, sock_connect=5)) as response:
            if response.status != 200:
                raise AgentTuiError("native_http_" + str(response.status))
            output = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"})
            await output.prepare(request)
            buffer = b""
            try:
                async for chunk in response.content.iter_any():
                    buffer += chunk
                    if len(buffer) > 1_000_000:
                        break
                    while b"\n\n" in buffer:
                        frame, buffer = buffer.split(b"\n\n", 1)
                        data = b"\n".join(line[5:].strip() for line in frame.splitlines() if line.startswith(b"data:"))
                        try:
                            payload = json.loads(data)
                        except (ValueError, UnicodeError):
                            continue
                        if isinstance(payload, dict) and self._event_matches(payload, remote):
                            value = {"directory": self.workdir, "payload": payload} if envelope else payload
                            packet = "data: " + json.dumps(self._sanitize(value), ensure_ascii=False) + "\n\n"
                            await asyncio.wait_for(output.write(packet.encode()), timeout=10)
            except (ConnectionError, asyncio.TimeoutError, ClientError):
                pass
            return output

    async def websocket(self, request, session_id: str, *, username: str, authorize: Callable[[], Any]):
        from aiohttp import web, WSMsgType
        async def permitted():
            result = authorize()
            return bool(await result if inspect.isawaitable(result) else result)
        if not await permitted():
            raise web.HTTPForbidden()
        session = self._session(session_id)
        remote = _remote_id(session.get("remote_session_id") or "")
        binding = await self.ensure(session_id, remote)
        if os.name != "posix":
            raise web.HTTPServiceUnavailable(text="posix_required")
        import pty, fcntl, termios, struct
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 36, 120, 0, 0))
        def child_setup():
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        try:
            process = subprocess.Popen(
                [self.tmux_bin, "-S", str(self.socket), "attach-session", "-t", binding["tmux_name"]],
                stdin=slave, stdout=slave, stderr=slave, close_fds=True, preexec_fn=child_setup,
                env={**os.environ, "TERM": "xterm-256color"})
        except Exception:
            os.close(master)
            os.close(slave)
            raise AgentTuiError("attach_failed") from None
        os.close(slave)
        os.set_blocking(master, False)
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=MAX_INPUT + 1024)
        connection_id = secrets.token_hex(16)
        queue: asyncio.Queue = asyncio.Queue(maxsize=64)
        self._connections[connection_id] = {"session_id": session_id, "username": username}
        loop = asyncio.get_running_loop()
        overflow = asyncio.Event()
        def readable():
            try:
                data = os.read(master, 65536)
                if not data:
                    overflow.set()
                    return
                try:
                    queue.put_nowait(data)
                except asyncio.QueueFull:
                    overflow.set()
            except BlockingIOError:
                pass
            except OSError:
                overflow.set()
        loop.add_reader(master, readable)
        bytes_in = bytes_out = 0
        notice_after=self.db.query_one("SELECT COALESCE(MAX(id),0) n FROM session_events WHERE session_id=?",(session_id,))["n"]
        notice_check=0.0
        async def output_pump():
            nonlocal bytes_out,notice_after,notice_check
            while not ws.closed:
                if not await permitted():
                    await ws.close(code=4403, message=b"permission revoked")
                    break
                if overflow.is_set() or process.poll() is not None:
                    await ws.close(code=1013, message=b"reattach required")
                    break
                if time.monotonic()>=notice_check:
                    notice_check=time.monotonic()+1
                    for row in self.db.query("SELECT id,payload_json FROM session_events WHERE session_id=? AND type='input_ack' AND id>? ORDER BY id LIMIT 20",(session_id,notice_after)):
                        notice_after=row["id"]
                        try:await ws.send_json({"type":"action_ack",**json.loads(row["payload_json"])})
                        except (ValueError,TypeError):pass
                    from .duty_session import DutySessionManager
                    await ws.send_json({"type":"task_state",**DutySessionManager(self.db).task_info(session_id)})
                try:
                    data = await asyncio.wait_for(queue.get(), timeout=1)
                except asyncio.TimeoutError:
                    continue
                bytes_out += len(data)
                try:
                    await asyncio.wait_for(ws.send_bytes(data), timeout=10)
                except asyncio.TimeoutError:
                    await ws.close(code=1013)
                    break
        pump = None
        try:
            await ws.prepare(request)
            from .agent_authority import resolve_authority
            await ws.send_json({"type": "ready", "connection_id": connection_id, "binding": binding, "control": False,
                                "effective_permissions":resolve_authority(self.db, session_id)})
            pump = asyncio.create_task(output_pump())
            self.db.audit("web_user", username, "agent_tui_attached", detail={"session_id": session_id, "connection_id": connection_id}, channel="web")
            async for message in ws:
                if not await permitted():
                    await ws.close(code=4403)
                    break
                payload = None
                if message.type == WSMsgType.BINARY:
                    data = message.data
                elif message.type == WSMsgType.TEXT:
                    try:
                        payload = json.loads(message.data)
                    except ValueError:
                        continue
                    if not isinstance(payload, dict):
                        continue
                    kind = payload.get("type")
                    if kind in ("ping", "heartbeat"):
                        control = self._has_control(session_id, username, connection_id, renew=True)
                        await ws.send_json({"type": "control", "control": control,
                                            "effective_permissions":resolve_authority(self.db, session_id)})
                        continue
                    if kind == "resize":
                        # Viewport size is not an Agent instruction; observers
                        # may resize so the native TUI fills the browser pane.
                        try:
                            cols = max(20, min(400, int(payload.get("cols", 120))))
                            rows = max(5, min(200, int(payload.get("rows", 36))))
                        except (TypeError, ValueError):
                            continue
                        fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
                        await asyncio.to_thread(self._tmux, "resize-window", "-t", binding["tmux_name"], "-x", str(cols), "-y", str(rows))
                        continue
                    if kind == "release":
                        self.release_control(session_id, username, connection_id)
                        continue
                    if kind == "terminal_response":
                        # Terminal capability/color/cursor reports are not user
                        # keystrokes. Observers must answer native TUI probes;
                        # no plain text, Return or encoded keyboard event passes.
                        reply = payload.get("data")
                        if isinstance(reply, str) and len(reply) <= 256 and TERMINAL_REPLY.fullmatch(reply):
                            try:
                                os.write(master, reply.encode())
                            except (BlockingIOError, OSError):
                                await ws.close(code=1013)
                                break
                        continue
                    if kind != "input" or not isinstance(payload.get("data"), str):
                        continue
                    data = payload["data"].encode()
                else:
                    continue
                if not self._has_control(session_id, username, connection_id, renew=True):
                    continue
                if len(data) > MAX_INPUT:
                    await ws.close(code=1009)
                    break
                # Suspension is not an Agent instruction. Model/shell permissions
                # are also independently constrained by the scoped proxy.
                data = data.replace(b"\x1a", b"")
                if data:
                    try:
                        bytes_in += os.write(master, data)
                    except (BlockingIOError, OSError):
                        await ws.close(code=1013)
                        break
                    self._touch(session_id)
        finally:
            loop.remove_reader(master)
            if pump:
                pump.cancel()
                await asyncio.gather(pump, return_exceptions=True)
            self.release_control(session_id, username, connection_id)
            self._connections.pop(connection_id, None)
            os.close(master)
            if process.poll() is None:
                process.terminate()
                try:
                    await asyncio.to_thread(process.wait, 2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    await asyncio.to_thread(process.wait, 2)
            self.db.audit("web_user", username, "agent_tui_detached",
                          detail={"session_id": session_id, "bytes_in": bytes_in, "bytes_out": bytes_out}, channel="web")
        return ws


def launch_native_attach(state_dir: str, session_id: str) -> None:
    """Trusted tmux entry point; scope credentials never enter argv."""
    session_id = _local_id(session_id)
    path = Path(state_dir).resolve() / "secrets" / (hashlib.sha256(session_id.encode()).hexdigest() + ".json")
    config = _read_private(path)
    if config.get("session_id") != session_id:
        raise AgentTuiError("runtime_binding_changed")
    remote = _remote_id(config.get("remote_id"))
    token = config.get("token")
    if not isinstance(token, str) or len(token) < 32:
        raise AgentTuiError("invalid_runtime_file")
    url = str(config.get("proxy_url") or "")
    if not re.fullmatch(r"http://(?:127\.0\.0\.1|\[::1\]):\d{1,5}", url):
        raise AgentTuiError("invalid_proxy_url")
    binary = str(config.get("mimo_bin") or "")
    workdir = str(config.get("directory") or "")
    home = str(config.get("home") or "")
    if not os.path.isabs(binary) or not os.path.isabs(workdir) or not os.path.isabs(home):
        raise AgentTuiError("invalid_runtime_file")
    env = {key: value for key, value in os.environ.items() if key in ("LANG", "LC_ALL", "LC_CTYPE", "TERM", "COLORTERM", "TMPDIR")}
    env.update(HOME=home, XDG_CONFIG_HOME=str(Path(home) / ".config"), XDG_DATA_HOME=str(Path(home) / ".local/share"),
               XDG_CACHE_HOME=str(Path(home) / ".cache"),
               PATH=os.pathsep.join([str(Path(binary).parent), "/usr/local/bin", "/usr/bin", "/bin"]), TERM="xterm-256color",
               MIMOCODE_SERVER_USERNAME=session_id, MIMOCODE_SERVER_PASSWORD=token,
               MIMOCODE_DISABLE_MODELS_FETCH="1",
               EDITOR="/bin/false", VISUAL="/bin/false", BROWSER="/bin/false")
    os.chdir(workdir)
    args = [binary, "attach", url, "--dir", workdir]
    if not config.get("start_home"):
        args.extend(["--session", remote])
    os.execvpe(binary, args, env)


def main(argv=None) -> int:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["launch"])
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--session", required=True)
    args = parser.parse_args(argv)
    launch_native_attach(args.state_dir, args.session)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
