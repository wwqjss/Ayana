"""阿里云 RAM 接入：多账户条目，能力随授权伸缩（对齐 SSH 连接语义）。

- 一条接入 = 一个账户 × 一个地域：名称 + AccessKey + Region + 权限表 + 绑定资产。
- 边界 = RAM 策略本身；权限表粘贴策略源码，Effect=Allow 收动作、Deny 扣减，即能力清单。
- 清单外不执行、无权限不重试；只读上下文只放行只读动作（List/Describe/Get/Query）。
- 配置优先级（与 llm_* 一致）：DB meta（Web 设置页）> config.json > 构造默认。
"""

from __future__ import annotations

import fnmatch
import hashlib
import hmac
import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Sequence
from uuid import uuid4

from datetime import datetime, timezone

from .db import Database, new_id

CONNECTIONS_META_KEY = "ram_connections"
# 旧单配置键（迁移用）：有值且无 ram_connections 时合成一条「默认」接入
_LEGACY_META_KEYS = {
    "enabled": "ram_enabled",
    "region": "ram_region",
    "policies": "ram_policies",
    "access_key_id": "ram_access_key_id",
    "access_key_secret": "ram_access_key_secret",
}


class RamError(Exception):
    def __init__(self, code: str, message: str = "", detail: dict | None = None):
        self.code = code
        self.message = message or code
        self.detail = detail if isinstance(detail, dict) else {}
        super().__init__(self.message)


# 产品默认 API 版本（action 未显式给 version 时用）
PRODUCT_VERSIONS: dict[str, str] = {
    "ecs": "2014-05-26",
    "ram": "2015-05-01",
    "vpc": "2016-04-28",
    "rds": "2014-08-15",
    "cms": "2019-01-01",
    "slb": "2014-05-15",
    "swas-open": "2020-06-01",
}

# 只读类动作前缀（只读上下文放行判定）
_READ_PREFIXES = ("List", "Describe", "Get", "Query", "Head")


def is_read_action(action: str) -> bool:
    return action.startswith(_READ_PREFIXES)


def match_action(pattern: str, key: str) -> bool:
    """能力清单匹配：支持 * 通配（如 swas-open:*）。"""
    if pattern == "*":
        return True
    if pattern == key:
        return True
    if "*" in pattern:
        return fnmatch.fnmatchcase(key, pattern)
    return False


def parse_policy_documents(texts: Sequence[str]) -> dict[str, Any]:
    """解析 RAM 策略源码（可多份）：Effect=Allow 收动作，Deny 做扣减。"""
    allow: list[str] = []
    deny: list[str] = []
    errors: dict[str, str] = {}
    for idx, text in enumerate(texts):
        raw = (text or "").strip()
        if not raw:
            continue
        try:
            doc = json.loads(raw)
        except (TypeError, ValueError) as exc:
            errors[f"policy[{idx}]"] = f"JSON 解析失败: {exc}"
            continue
        if not isinstance(doc, dict):
            errors[f"policy[{idx}]"] = "策略必须是 JSON 对象"
            continue
        stmts = doc.get("Statement")
        if isinstance(stmts, dict):
            stmts = [stmts]
        if not isinstance(stmts, list):
            errors[f"policy[{idx}]"] = "缺少 Statement"
            continue
        for stmt in stmts:
            if not isinstance(stmt, dict):
                continue
            effect = str(stmt.get("Effect") or "Allow").lower()
            actions = stmt.get("Action")
            if isinstance(actions, str):
                actions = [actions]
            if not isinstance(actions, list):
                continue
            bucket = deny if effect == "deny" else allow
            bucket.extend(str(a).strip() for a in actions if str(a).strip())
    kept = [a for a in allow if not any(match_action(d, a) or match_action(a, d) for d in deny)]
    return {"allow": kept, "deny": deny, "errors": errors}


def percent_encode(value: str) -> str:
    """阿里云 RPC 规范的 RFC3986 百分号编码（保留字符仅 -_.~）。"""
    out = []
    for b in str(value).encode("utf-8"):
        c = chr(b)
        if c.isascii() and (c.isalnum() or c in "-_.~"):
            out.append(c)
        else:
            out.append(f"%{b:02X}")
    return "".join(out)


def canonical_query(params: dict[str, Any]) -> str:
    items = sorted((str(k), str(v)) for k, v in params.items())
    return "&".join(f"{percent_encode(k)}={percent_encode(v)}" for k, v in items)


def sign(secret: str, params: dict[str, Any], *, method: str = "GET") -> str:
    to_sign = f"{method}&{percent_encode('/')}&{percent_encode(canonical_query(params))}"
    digest = hmac.new(f"{secret}&".encode("utf-8"), to_sign.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("ascii")


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class AliyunRpcClient:
    """通用 RPC 签名客户端；fetch 可注入（测试替身）。"""

    def __init__(self, access_key_id: str, access_key_secret: str, *,
                 region: str = "", timeout: float = 8.0,
                 fetch: Callable[[str], tuple[int, bytes]] | None = None):
        self.access_key_id = access_key_id
        self.access_key_secret = access_key_secret
        self.region = region
        self.timeout = timeout
        self._fetch = fetch or self._http

    @staticmethod
    def _http(url: str) -> tuple[int, bytes]:
        try:
            with urllib.request.urlopen(url, timeout=10) as resp:
                return int(resp.status), resp.read()
        except urllib.error.HTTPError as e:
            return int(e.code), e.read()

    def build_url(self, product: str, version: str, action: str,
                  params: dict[str, Any] | None = None) -> str:
        query: dict[str, Any] = {
            "Format": "JSON",
            "Version": version,
            "AccessKeyId": self.access_key_id,
            "SignatureMethod": "HMAC-SHA1",
            "SignatureVersion": "1.0",
            "SignatureNonce": uuid4().hex,
            "Timestamp": _iso_now(),
            "Action": action,
        }
        if self.region:
            query["RegionId"] = self.region
        for k, v in (params or {}).items():
            if v is not None:
                query[str(k)] = v
        query["Signature"] = sign(self.access_key_secret, query)
        return f"https://{product}.aliyuncs.com/?{urllib.parse.urlencode(query)}"

    def request(self, product: str, version: str, action: str,
                params: dict[str, Any] | None = None) -> dict[str, Any]:
        url = self.build_url(product, version, action, params)
        try:
            status, body = self._fetch(url)
        except Exception as exc:  # noqa: BLE001 — 网络故障显式分类
            raise RamError("network", str(exc)[:160]) from exc
        try:
            data = json.loads(body.decode("utf-8")) if body else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            data = {}
        code = str(data.get("Code") or "")
        if status >= 400 or code:
            low = code.lower()
            if "forbidden" in low or "permission" in low or "accessdenied" in low:
                raise RamError("denied", data.get("Message") or code or "denied",
                               {"code": code, "action": action})
            if "signature" in low or "accesskeyid" in low:
                raise RamError("auth_failed", data.get("Message") or code,
                               {"code": code, "action": action})
            raise RamError("api_error", data.get("Message") or code or f"http_{status}",
                           {"code": code, "action": action, "status": status})
        return data


def _normalize_entry(raw: dict[str, Any], fallback_id: str = "") -> dict[str, Any]:
    policies = raw.get("policies")
    if not isinstance(policies, list):
        policies = []
    assets = raw.get("assets")
    if not isinstance(assets, list):
        assets = []
    parsed = parse_policy_documents([str(p) for p in policies])
    return {
        "id": str(raw.get("id") or fallback_id or new_id("rc")),
        "name": str(raw.get("name") or "")[:64],
        "enabled": bool(raw.get("enabled", True)),
        "region": str(raw.get("region") or "")[:32],
        "access_key_id": str(raw.get("access_key_id") or "")[:256],
        "access_key_secret": str(raw.get("access_key_secret") or "")[:256],
        "policies": [str(p) for p in policies],
        "assets": [str(a) for a in assets][:64],
        "allow": parsed["allow"],
        "policy_errors": parsed["errors"],
    }


class RamAccess:
    """多账户 RAM 面：按条目隔离权限表与调用门。"""

    def __init__(self, client: AliyunRpcClient | None = None, db: Database | None = None, *,
                 connections: Sequence[dict[str, Any]] = (),
                 cfg: dict[str, Any] | None = None):
        self._explicit_client = client
        self.db = db
        self.cfg = cfg or {}
        self._def_connections = tuple(connections)
        self._built: dict[tuple[str, str, str], AliyunRpcClient] = {}

    @classmethod
    def from_config(cls, cfg: dict[str, Any], db: Database | None = None) -> "RamAccess":
        return cls(None, db, cfg=cfg)

    # ---- 配置解析 ----

    def _meta_value(self, meta_key: str) -> str | None:
        if not self.db:
            return None
        row = self.db.query_one("SELECT value FROM meta WHERE key=?", (meta_key,))
        return None if row is None else str(row["value"] or "")

    def _legacy_entry(self) -> dict[str, Any] | None:
        """旧单配置键 → 合成一条「默认」接入；全空则 None。"""
        raw = {name: self._meta_value(key) for name, key in _LEGACY_META_KEYS.items()}
        if all(v is None for v in raw.values()):
            ram = self.cfg.get("ram") if isinstance(self.cfg.get("ram"), dict) else {}
            raw = {
                "enabled": ram.get("enabled"),
                "region": ram.get("region"),
                "policies": ram.get("policies"),
                "access_key_id": ram.get("access_key_id") or self.cfg.get("ram_access_key_id"),
                "access_key_secret": ram.get("access_key_secret") or self.cfg.get("ram_access_key_secret"),
            }
            if not any(raw.values()):
                return None
        policies = raw.get("policies") or "[]"
        try:
            policy_list = [str(p) for p in json.loads(policies)] if isinstance(policies, str) else list(policies or [])
        except (TypeError, ValueError):
            policy_list = []
        return {
            "name": "默认",
            "enabled": str(raw.get("enabled") or "").strip().lower() in ("1", "true", "yes", "on"),
            "region": str(raw.get("region") or ""),
            "access_key_id": str(raw.get("access_key_id") or ""),
            "access_key_secret": str(raw.get("access_key_secret") or ""),
            "policies": policy_list,
            "assets": [],
        }

    def connections(self) -> list[dict[str, Any]]:
        raw = self._meta_value(CONNECTIONS_META_KEY)
        entries: list[dict[str, Any]] = []
        if raw is not None:
            try:
                items = json.loads(raw or "[]")
            except (TypeError, ValueError):
                items = []
            if isinstance(items, list):
                entries = [e for e in items if isinstance(e, dict)]
        else:
            legacy = self._legacy_entry()
            if legacy is not None:
                entries = [legacy]
            elif self._def_connections:
                entries = [dict(e) for e in self._def_connections]
        return [_normalize_entry(e, fallback_id=f"rc-{i}") for i, e in enumerate(entries)]

    def _get_client(self, entry: dict[str, Any]) -> AliyunRpcClient | None:
        if self._explicit_client is not None:
            return self._explicit_client
        ak, sk, region = entry["access_key_id"], entry["access_key_secret"], entry["region"]
        if not ak or not sk:
            return None
        key = (ak, sk, region)
        if key not in self._built:
            self._built = {key: AliyunRpcClient(ak, sk, region=region)}
        return self._built[key]

    # ---- 选择 ----

    def pick(self, *, connection: str = "", asset_id: str = "") -> dict[str, Any]:
        conns = self.connections()
        if not conns:
            raise RamError("not_configured", "未配置任何 RAM 接入")
        if connection:
            for c in conns:
                if c["id"] == connection or c["name"] == connection:
                    return c
            raise RamError("connection_not_found", f"找不到接入 {connection}",
                           {"connections": [c["name"] for c in conns]})
        if asset_id:
            for c in conns:
                if c["enabled"] and asset_id in c["assets"]:
                    return c
            raise RamError("asset_unbound", f"资产 {asset_id} 未绑定任何 RAM 接入",
                           {"connections": [{"name": c["name"], "assets": c["assets"]} for c in conns]})
        for c in conns:
            if c["enabled"]:
                return c
        raise RamError("not_configured", "没有启用中的 RAM 接入")

    def connection_for_asset(self, asset_id: str) -> dict[str, Any] | None:
        try:
            return self.pick(asset_id=asset_id)
        except RamError:
            return None

    # ---- 能力面 ----

    def capabilities(self) -> dict[str, Any]:
        conns = []
        for c in self.connections():
            conns.append({
                "id": c["id"],
                "name": c["name"],
                "enabled": c["enabled"],
                "region": c["region"],
                "assets": c["assets"],
                "effective_actions": list(c["allow"]),
                "policy_errors": c["policy_errors"],
                "ready": bool(c["access_key_id"] and c["access_key_secret"] and self._get_client(c)),
            })
        return {"connections": conns}

    # ---- 调用门 ----

    def call(self, product: str, action: str, params: dict[str, Any] | None = None, *,
             version: str = "", readonly_ctx: bool = False,
             connection: str = "", asset_id: str = "") -> dict[str, Any]:
        entry = self.pick(connection=connection, asset_id=asset_id)
        client = self._get_client(entry)
        if not entry["enabled"] or not client:
            raise RamError("not_configured",
                           f"接入 {entry['name']} 未启用或缺凭据",
                           {"connection": entry["name"]})
        key = f"{product}:{action}"
        effective = entry["allow"]
        if not any(match_action(pattern, key) for pattern in effective):
            raise RamError(
                "not_in_capabilities",
                f"{key} 不在 {entry['name']} 的能力清单内，不执行",
                {"connection": entry["name"], "effective_actions": effective},
            )
        if readonly_ctx and not is_read_action(action):
            raise RamError("readonly_rejects_write",
                           "只读上下文只允许只读动作（List/Describe/Get/Query）",
                           {"action": key})
        ver = version or PRODUCT_VERSIONS.get(product) or ""
        if not ver:
            raise RamError("unknown_product", f"未知产品 {product}，请显式给 version",
                           {"product": product})
        data = client.request(product, ver, action, params)
        return {"ok": True, "action": key, "connection": entry["name"], "data": data}
