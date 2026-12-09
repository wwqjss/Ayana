"""SQLite 持久化：基线 schema、短事务写入通道。

无 Agent 版本不携带旧库迁移链：新库直接初始化到当前 SCHEMA_VERSION。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA_VERSION = 1


def now() -> float:
    return time.time()


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
PRAGMA synchronous=FULL;
PRAGMA busy_timeout=5000;

CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS schema_migrations (
  version INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  applied_at REAL NOT NULL,
  checksum TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  username TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  totp_secret TEXT NOT NULL DEFAULT '',
  totp_enabled INTEGER NOT NULL DEFAULT 0,
  is_admin INTEGER NOT NULL DEFAULT 1,
  must_change_password INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS recovery_codes (
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  code_hash TEXT NOT NULL,
  used_at REAL
);

CREATE TABLE IF NOT EXISTS web_sessions (
  id TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  csrf_token TEXT NOT NULL,
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  ip TEXT NOT NULL DEFAULT '',
  ua TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS login_attempts (
  id INTEGER PRIMARY KEY,
  username TEXT NOT NULL,
  at REAL NOT NULL,
  ok INTEGER NOT NULL,
  ip TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS assets (
  id TEXT PRIMARY KEY,
  display_name TEXT NOT NULL,
  read_alias TEXT NOT NULL UNIQUE,
  write_alias TEXT NOT NULL UNIQUE,
  expected_host_id TEXT NOT NULL DEFAULT '',
  host_id_verified_at REAL,
  prom_asset TEXT NOT NULL DEFAULT '',
  host TEXT NOT NULL DEFAULT '',
  enabled INTEGER NOT NULL DEFAULT 1,
  notes TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS objects (
  id TEXT PRIMARY KEY,
  asset_id TEXT NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
  kind TEXT NOT NULL, -- service|container|port|probe|filesystem
  name TEXT NOT NULL,
  unit TEXT NOT NULL DEFAULT '',
  container TEXT NOT NULL DEFAULT '',
  port INTEGER,
  protocol TEXT NOT NULL DEFAULT '',
  external_probe TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  UNIQUE(asset_id, kind, name)
);

CREATE TABLE IF NOT EXISTS config_versions (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  created_at REAL NOT NULL,
  created_by TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY,
  at REAL NOT NULL,
  actor_type TEXT NOT NULL,
  actor_id TEXT NOT NULL,
  entry TEXT NOT NULL,
  asset_id TEXT NOT NULL DEFAULT '',
  object_id TEXT NOT NULL DEFAULT '',
  action_id TEXT NOT NULL DEFAULT '',
  detail_json TEXT NOT NULL DEFAULT '{}',
  decision_id TEXT NOT NULL DEFAULT '',
  incident_id TEXT NOT NULL DEFAULT '',
  channel TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS alert_episodes (
  id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  starts_at_norm TEXT NOT NULL,
  alertname TEXT NOT NULL,
  status TEXT NOT NULL, -- firing|resolved
  asset_id TEXT NOT NULL DEFAULT '',
  object_id TEXT NOT NULL DEFAULT '',
  incident_id TEXT NOT NULL DEFAULT '',
  first_seen REAL NOT NULL,
  last_seen REAL NOT NULL,
  receive_count INTEGER NOT NULL DEFAULT 1,
  labels_json TEXT NOT NULL DEFAULT '{}',
  annotations_json TEXT NOT NULL DEFAULT '{}',
  source_state TEXT NOT NULL DEFAULT 'firing',
  last_reconciled_at REAL,
  silenced INTEGER NOT NULL DEFAULT 0,
  inhibited INTEGER NOT NULL DEFAULT 0,
  source_health TEXT NOT NULL DEFAULT 'ok',
  problem_family TEXT NOT NULL DEFAULT '',
  quarantine_reason TEXT NOT NULL DEFAULT '',
  canonical_object TEXT NOT NULL DEFAULT '',
  UNIQUE(source_id, fingerprint, starts_at_norm)
);

CREATE TABLE IF NOT EXISTS incidents (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  asset_id TEXT NOT NULL DEFAULT '',
  object_id TEXT NOT NULL DEFAULT '',
  severity TEXT NOT NULL DEFAULT 'warning',
  status TEXT NOT NULL DEFAULT 'open', -- open|resolved|closed
  stage TEXT NOT NULL DEFAULT 'pending', -- pending|watching|done
  need_human INTEGER NOT NULL DEFAULT 0,
  need_human_reason TEXT NOT NULL DEFAULT '',
  summary TEXT NOT NULL DEFAULT '',
  generation INTEGER NOT NULL DEFAULT 1,
  outcome TEXT NOT NULL DEFAULT '', -- recovered|unrecovered|unknown|closed_unverified|''
  resolution_basis TEXT NOT NULL DEFAULT '',
  closed_at REAL,
  close_reason TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  resolved_at REAL
);

CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY,
  incident_id TEXT NOT NULL DEFAULT '',
  episode_id TEXT NOT NULL DEFAULT '',
  at REAL NOT NULL,
  type TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  payload_json TEXT NOT NULL DEFAULT '{}',
  source_state TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS notification_outbox (
  id TEXT PRIMARY KEY,
  dedup_key TEXT NOT NULL UNIQUE,
  channel TEXT NOT NULL,
  channel_id TEXT NOT NULL DEFAULT '',
  target TEXT NOT NULL,
  body TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'pending',
  tries INTEGER NOT NULL DEFAULT 0,
  last_error TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  last_try_at REAL NOT NULL DEFAULT 0,
  next_try_at REAL NOT NULL DEFAULT 0,
  sent_at REAL
);

CREATE TABLE IF NOT EXISTS notify_channels (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  kind TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1,
  config_json TEXT NOT NULL DEFAULT '{}',
  secret_enc BLOB NOT NULL DEFAULT X'',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  last_test_at REAL,
  last_test_ok INTEGER,
  last_test_error TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS aibot_seen_targets (
  channel_id TEXT NOT NULL,
  target_id TEXT NOT NULL,
  chattype TEXT NOT NULL DEFAULT '',
  userid TEXT NOT NULL DEFAULT '',
  first_seen_at REAL NOT NULL,
  last_seen_at REAL NOT NULL,
  last_msgtype TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (channel_id, target_id)
);

CREATE TABLE IF NOT EXISTS message_log (
  id TEXT PRIMARY KEY,
  at REAL NOT NULL,
  direction TEXT NOT NULL,
  platform TEXT NOT NULL DEFAULT '',
  channel_kind TEXT NOT NULL DEFAULT '',
  channel_id TEXT NOT NULL DEFAULT '',
  channel_name TEXT NOT NULL DEFAULT '',
  sender TEXT NOT NULL DEFAULT '',
  target TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '',
  replied INTEGER NOT NULL DEFAULT 0,
  reply_to TEXT NOT NULL DEFAULT '',
  reply_log_id TEXT NOT NULL DEFAULT '',
  detail_json TEXT NOT NULL DEFAULT '{}',
  outbox_id TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS node_watch_peers (
  node_id TEXT PRIMARY KEY,
  last_seq INTEGER NOT NULL DEFAULT 0,
  last_ts REAL NOT NULL DEFAULT 0,
  last_seen_at REAL,
  last_payload TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'unknown',
  incident_open INTEGER NOT NULL DEFAULT 0,
  last_alert_at REAL,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS node_watch_nonces (
  nonce TEXT PRIMARY KEY,
  seen_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS ext_transactions (
  id TEXT PRIMARY KEY,
  event_key TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  source_label TEXT NOT NULL DEFAULT '',
  asset_id TEXT NOT NULL DEFAULT '',
  object_id TEXT NOT NULL DEFAULT '',
  enabled INTEGER NOT NULL DEFAULT 1,
  watch_mode TEXT NOT NULL DEFAULT 'off',
  grace_sec INTEGER NOT NULL DEFAULT 300,
  expect_interval_sec INTEGER NOT NULL DEFAULT 0,
  timeout_sec INTEGER NOT NULL DEFAULT 0,
  schedule_json TEXT NOT NULL DEFAULT '{}',
  alert_on_failure INTEGER NOT NULL DEFAULT 1,
  alert_on_recovery INTEGER NOT NULL DEFAULT 1,
  alert_on_timeout INTEGER NOT NULL DEFAULT 1,
  alert_on_missing INTEGER NOT NULL DEFAULT 1,
  alert_on_collector INTEGER NOT NULL DEFAULT 1,
  resolve_delay_sec INTEGER NOT NULL DEFAULT 0,
  pending_resolve_at REAL NOT NULL DEFAULT 0,
  last_status TEXT NOT NULL DEFAULT 'unknown',
  last_run_id TEXT NOT NULL DEFAULT '',
  last_report_at REAL NOT NULL DEFAULT 0,
  last_success_at REAL NOT NULL DEFAULT 0,
  last_failure_at REAL NOT NULL DEFAULT 0,
  open_incident_id TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS ext_tokens (
  id TEXT PRIMARY KEY,
  transaction_id TEXT NOT NULL,
  token_hash TEXT NOT NULL UNIQUE,
  token_hint TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  revoked_at REAL,
  last_used_at REAL,
  rotated_from TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS ext_runs (
  id TEXT PRIMARY KEY,
  transaction_id TEXT NOT NULL,
  run_id TEXT NOT NULL,
  status TEXT NOT NULL,
  severity TEXT NOT NULL DEFAULT 'warning',
  message TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '',
  report_kind TEXT NOT NULL DEFAULT 'run',
  client_ts REAL,
  reported_at REAL NOT NULL,
  content_hash TEXT NOT NULL DEFAULT '',
  episode_id TEXT NOT NULL DEFAULT '',
  incident_id TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  UNIQUE(transaction_id, run_id)
);

CREATE TABLE IF NOT EXISTS ext_watch_marks (
  transaction_id TEXT NOT NULL,
  mark_key TEXT NOT NULL,
  created_at REAL NOT NULL,
  PRIMARY KEY (transaction_id, mark_key)
);

CREATE INDEX IF NOT EXISTS idx_episodes_incident ON alert_episodes(incident_id);
CREATE INDEX IF NOT EXISTS idx_incidents_status ON incidents(status, updated_at);
CREATE INDEX IF NOT EXISTS idx_events_incident ON events(incident_id, at);
CREATE INDEX IF NOT EXISTS idx_audit_at ON audit_log(at);
CREATE INDEX IF NOT EXISTS idx_outbox_state ON notification_outbox(state, created_at);
CREATE INDEX IF NOT EXISTS idx_msglog_at ON message_log(at);
CREATE INDEX IF NOT EXISTS idx_ext_runs_tx ON ext_runs(transaction_id, reported_at);
CREATE INDEX IF NOT EXISTS idx_ext_tokens_hash ON ext_tokens(token_hash);
CREATE TABLE IF NOT EXISTS dashboard_panels (
  id TEXT PRIMARY KEY,
  scope TEXT NOT NULL,
  config_json TEXT NOT NULL,
  revision INTEGER NOT NULL DEFAULT 1,
  deleted_at REAL NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  updated_by TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_dashboard_scope ON dashboard_panels(scope,deleted_at);
"""


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class Database:
    """单写者短事务；事务内不做网络 IO。"""

    def __init__(self, path: str | Path):
        self.path = str(path)
        self._local = threading.local()
        self._write_lock = threading.RLock()
        try:
            self._init_schema()
        except Exception:
            try:
                self.close()
            except Exception:
                pass
            raise

    def _connect(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=5.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA busy_timeout=5000")
            self._local.conn = conn
        return conn

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            finally:
                self._local.conn = None

    def _init_schema(self) -> None:
        conn = self._connect()
        with self._write_lock:
            conn.executescript(SCHEMA)
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, name, applied_at)"
                " VALUES(?,?,?)",
                (SCHEMA_VERSION, "baseline", now()),
            )
            from .dashboards import seed_defaults
            seed_defaults(conn)
            conn.commit()

    def schema_version(self) -> int:
        row = self._connect().execute(
            "SELECT value FROM meta WHERE key='schema_version'"
        ).fetchone()
        try:
            return int(row["value"]) if row else 0
        except Exception:
            return 0

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """短事务。嵌套 tx 只在最外层提交/回滚，内层共享同一事务。"""
        conn = self._connect()
        with self._write_lock:
            depth = getattr(self._local, "tx_depth", 0)
            self._local.tx_depth = depth + 1
            try:
                yield conn
                if depth == 0:
                    conn.commit()
            except Exception:
                if depth == 0:
                    conn.rollback()
                raise
            finally:
                self._local.tx_depth = depth

    def execute(self, sql: str, params: tuple | dict = ()) -> sqlite3.Cursor:
        conn = self._connect()
        with self._write_lock:
            cur = conn.execute(sql, params)
            if getattr(self._local, "tx_depth", 0) == 0:
                conn.commit()
            return cur

    def query(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        conn = self._connect()
        return list(conn.execute(sql, params))

    def query_one(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        conn = self._connect()
        return conn.execute(sql, params).fetchone()

    def audit(
        self,
        actor_type: str,
        actor_id: str,
        entry: str,
        *,
        asset_id: str = "",
        object_id: str = "",
        action_id: str = "",
        detail: dict | None = None,
        decision_id: str = "",
        incident_id: str = "",
        channel: str = "",
    ) -> None:
        self.execute(
            "INSERT INTO audit_log(at, actor_type, actor_id, entry, asset_id, object_id,"
            " action_id, detail_json, decision_id, incident_id, channel) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                now(),
                actor_type,
                actor_id,
                entry,
                asset_id,
                object_id,
                action_id,
                json.dumps(detail or {}, ensure_ascii=False),
                decision_id,
                incident_id,
                channel,
            ),
        )

    def event(
        self,
        type_: str,
        title: str = "",
        incident_id: str = "",
        payload: dict | None = None,
        *,
        episode_id: str = "",
        source_state: str = "",
    ) -> int | None:
        """写入事件并返回事件 id。"""
        cur = self.execute(
            "INSERT INTO events(incident_id, episode_id, at, type, title, payload_json,"
            " source_state) VALUES(?,?,?,?,?,?,?)",
            (
                incident_id,
                episode_id,
                now(),
                type_,
                title,
                json.dumps(payload or {}, ensure_ascii=False),
                source_state,
            ),
        )
        return cur.lastrowid

    def snapshot_config(self, kind: str, payload: dict, created_by: str = "") -> None:
        self.execute(
            "INSERT INTO config_versions(kind, payload_json, created_at, created_by)"
            " VALUES(?,?,?,?)",
            (kind, json.dumps(payload, ensure_ascii=False), now(), created_by),
        )
