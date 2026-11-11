"""阿里云 RAM 接入：能力随授权伸缩（对齐 SSH 语义）。

- 边界 = RAM 策略本身（操作者授多少用多少），凭证走设置页（DB meta）/ secrets.json。
- 权限表 = 粘贴的 RAM 策略源码：Effect=Allow 收动作、Deny 扣减，即能力清单本体。
- 清单外不执行、无权限不重试；只读上下文只放行只读动作（List/Describe/Get/Query）。
"""

from __future__ import annotations

import base64
import fnmatch
import hashlib
import hmac
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import uuid4

from .db import Database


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


def parse_policy_documents(texts: list[str]) -> dict[str, Any]:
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
    # Deny 扣减：精确或通配覆盖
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


class RamAccess:
    """能力随授权伸缩的 RAM 面：权限表（粘贴的 RAM 策略）即能力清单本体。

    配置解析优先级（与 llm_* 一致）：DB meta（Web 设置页）> config.json > 构造默认。
    """

    META_KEYS = {
        "enabled": "ram_enabled",
        "region": "ram_region",
        "policies": "ram_policies",
        "access_key_id": "ram_access_key_id",
        "access_key_secret": "ram_access_key_secret",
    }

    def __init__(self, client: AliyunRpcClient | None = None, db: Database | None = None, *,
                 allow: tuple[str, ...] = (), enabled: bool = True,
                 cfg: dict[str, Any] | None = None):
        self._explicit_client = client
        self.db = db
        self.cfg = cfg or {}
        self._def_allow = tuple(allow)
        self._def_enabled = enabled
        self._built: dict[tuple[str, str, str], AliyunRpcClient] = {}

    @classmethod
    def from_config(cls, cfg: dict[str, Any], db: Database | None = None) -> "RamAccess":
        # 配置面默认关闭：只有显式 enabled（config/meta）才启用
        return cls(None, db, cfg=cfg, enabled=False)

    # ---- 配置解析 ----

    def _meta_value(self, meta_key: str) -> str | None:
        if not self.db:
            return None
        row = self.db.query_one("SELECT value FROM meta WHERE key=?", (meta_key,))
        return None if row is None else str(row["value"] or "")

    def policies(self) -> list[str]:
        raw = self._meta_value(self.META_KEYS["policies"])
        if raw is None:
            cfg_policies = (self.cfg.get("ram") or {}).get("policies") if isinstance(self.cfg.get("ram"), dict) else None
            if isinstance(cfg_policies, list):
                return [str(p) for p in cfg_policies]
            return []
        try:
            items = json.loads(raw or "[]")
        except (TypeError, ValueError):
            return []
        return [str(p) for p in items] if isinstance(items, list) else []

    def settings(self) -> dict[str, Any]:
        ram = self.cfg.get("ram") if isinstance(self.cfg.get("ram"), dict) else {}

        def pick(meta_key: str, fallback: Any) -> Any:
            v = self._meta_value(meta_key)
            return fallback if v is None else v

        enabled_raw = pick(self.META_KEYS["enabled"], None)
        if enabled_raw is not None:
            enabled = enabled_raw.strip().lower() in ("1", "true", "yes", "on")
        else:
            enabled = bool(ram.get("enabled", self._def_enabled))
        parsed = parse_policy_documents(self.policies())
        allow = tuple(parsed["allow"]) or self._def_allow
        # 凭据扁平 SECRET_KEYS 兜底（secrets.json / AYANA_* 环境变量）
        ak = pick(self.META_KEYS["access_key_id"],
                  str(ram.get("access_key_id") or self.cfg.get("ram_access_key_id") or ""))
        sk = pick(self.META_KEYS["access_key_secret"],
                  str(ram.get("access_key_secret") or self.cfg.get("ram_access_key_secret") or ""))
        return {
            "enabled": enabled,
            "region": str(pick(self.META_KEYS["region"], ram.get("region", "")) or ""),
            "policies": self.policies(),
            "policy_errors": parsed["errors"],
            "allow": allow,
            "access_key_id": ak,
            "access_key_secret": sk,
        }

    def _get_client(self) -> AliyunRpcClient | None:
        if self._explicit_client is not None:
            return self._explicit_client
        s = self.settings()
        ak, sk, region = s["access_key_id"], s["access_key_secret"], s["region"]
        if not ak or not sk:
            return None
        key = (ak, sk, region)
        if key not in self._built:
            self._built = {key: AliyunRpcClient(ak, sk, region=region)}
        return self._built[key]

    # ---- 能力面 ----

    def effective_actions(self) -> list[str]:
        return list(self.settings()["allow"])

    def capabilities(self) -> dict[str, Any]:
        s = self.settings()
        return {
            "enabled": bool(s["enabled"] and self._get_client() is not None),
            "policies": s["policies"],
            "policy_errors": s["policy_errors"],
            "effective_actions": self.effective_actions(),
        }

    # ---- 调用门 ----

    def call(self, product: str, action: str, params: dict[str, Any] | None = None, *,
             version: str = "", readonly_ctx: bool = False) -> dict[str, Any]:
        s = self.settings()
        client = self._get_client()
        if not s["enabled"] or not client:
            raise RamError("not_configured", "RAM 未启用或缺凭据")
        key = f"{product}:{action}"
        effective = self.effective_actions()
        if not any(match_action(pattern, key) for pattern in effective):
            raise RamError(
                "not_in_capabilities",
                f"{key} 不在能力清单内，不执行",
                {"effective_actions": effective},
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
        return {"ok": True, "action": key, "data": data}
