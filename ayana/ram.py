"""阿里云 RAM 接入：多账户条目，能力随授权伸缩（对齐 SSH 连接语义）。

- 一条接入 = 一个云账户：名称 + 云厂商 + AccessKey + 地域 + 备注 + 多份命名权限表 + 绑定资产。
- 边界 = 云端 RAM 策略 × 本地权限表 × Agent 执行策略；权限表只是本地执行约束，
  不修改云端授权。清单外不执行、无权限不重试。
- 云操作必须明确目标接入（connection）；资产可绑定多个账户，不隐式挑选。
- 只读上下文只放行只读动作（List/Describe/Get/Query/Head）。
- 配置优先级（与 llm_* 一致）：DB meta（Web 设置页）> config.json > 构造默认。
"""

from __future__ import annotations

import fnmatch
import hashlib
import hmac
import base64
import json
import re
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

VENDORS = ("aliyun",)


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

# 保留字段：动作名、协议与签名参数由客户端生成，params 不得覆盖。
# 否则会出现"授权检查用 action 参数、实际签名用被覆盖的动作"的审计失真。
_RESERVED_PARAMS = frozenset({
    "Action", "Version", "Format", "AccessKeyId", "AccessKeySecret",
    "SecurityToken", "SignatureMethod", "SignatureVersion", "SignatureNonce",
    "Timestamp", "Signature",
})

# 连接测试：地域发现动作（按序尝试）
REGION_DISCOVERY = {
    "aliyun": (
        ("swas-open", "2020-06-01", "ListRegions"),
        ("ecs", "2014-05-26", "DescribeRegions"),
    ),
}

CAPABILITY_PROBE_CAP = 20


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


# 官方公开端点注册表（免鉴权）：产品码与端点主机名不一定同名
# （如 swas-open 的端点是 swas.<region>.aliyuncs.com），不能按 {product}.aliyuncs.com 猜。
ENDPOINT_REGISTRY_URL = "https://api.aliyun.com/meta/v1/products/{code}/endpoints.json"


def fetch_endpoint_registry(product: str, *,
                            fetch: Callable[[str], tuple[int, bytes]] | None = None) -> dict[str, Any]:
    """解析官方端点注册表 → {by_region, regions, central}；失败返回 {}。"""
    url = ENDPOINT_REGISTRY_URL.format(code=(product or "").lower())
    try:
        if fetch is not None:
            status, body = fetch(url)
        else:
            status, body = AliyunRpcClient._http(url)
        if status >= 400:
            return {}
        text = body.decode("utf-8") if isinstance(body, (bytes, bytearray)) else str(body or "")
        data = json.loads(text or "{}")
    except Exception:  # noqa: BLE001 — 注册表不可用时退回模板
        return {}
    payload = data.get("data") if isinstance(data, dict) else None
    if not isinstance(payload, dict):
        return {}
    by_region: dict[str, str] = {}
    regions: list[str] = []
    endpoints = payload.get("endpoints")
    for e in endpoints if isinstance(endpoints, list) else ():
        if not isinstance(e, dict):
            continue
        host = e.get("public") or e.get("endpoint")
        rid = str(e.get("regionId") or "")
        if isinstance(host, str) and host and rid and rid not in by_region:
            by_region[rid] = host
            regions.append(rid)
    central = ""
    if not by_region:
        host = payload.get("endpoint") or payload.get("public")
        if isinstance(host, str):
            central = host
    return {"by_region": by_region, "regions": regions, "central": central}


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
        self._endpoint_cache: dict[tuple[str, str], str] = {}

    @staticmethod
    def _http(url: str) -> tuple[int, bytes]:
        try:
            with urllib.request.urlopen(url, timeout=10) as resp:
                return int(resp.status), resp.read()
        except urllib.error.HTTPError as e:
            return int(e.code), e.read()

    def endpoint_host(self, product: str, *, region: str | None = None) -> str:
        """端点主机：注册表优先，模板兜底。"""
        region = self.region.strip() if region is None else region
        if region and (len(region) > 63 or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", region)):
            raise RamError("bad_region", "阿里云地域 ID 格式错误")
        product = product.lower()
        key = (product, region)
        if key in self._endpoint_cache:
            return self._endpoint_cache[key]
        info = fetch_endpoint_registry(product, fetch=self._fetch)
        host = ""
        if info:
            host = info["by_region"].get(region) or info.get("central") or ""
            if not host and info["by_region"] and not region:
                host = next(iter(info["by_region"].values()))
        if not host:
            if product == "swas-open":
                # ListRegions 可从杭州端点引导发现，无需在请求里传 RegionId。
                host = f"swas.{region or 'cn-hangzhou'}.aliyuncs.com"
            else:
                host = f"{product}.{region}.aliyuncs.com" if region else f"{product}.aliyuncs.com"
        self._endpoint_cache[key] = host
        return host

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
        for k, v in (params or {}).items():
            if v is not None:
                key = str(k)
                if key in _RESERVED_PARAMS:
                    raise RamError(
                        "reserved_param",
                        f"params 不得包含保留字段 {key}；动作以 action 参数为准，签名与协议字段由客户端生成。",
                        {"param": key},
                    )
                query[key] = v
        region = str(query.get("RegionId") or self.region).strip()
        if region:
            query["RegionId"] = region
        elif product == "swas-open" and action in ("ListInstances", "ListFirewallRules"):
            raise RamError("region_required", "请在账户设置中填写实例所在地域，或在 params 中传入 RegionId")
        else:
            query.pop("RegionId", None)
        host = self.endpoint_host(product, region=region)
        query["Signature"] = sign(self.access_key_secret, query)
        return f"https://{host}/?{urllib.parse.urlencode(query)}"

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


def _normalize_policies(raw: Any) -> list[dict[str, str]]:
    """兼容旧字符串权限表；统一为 [{name, text}]。"""
    if not isinstance(raw, list):
        return []
    out: list[dict[str, str]] = []
    for idx, item in enumerate(raw):
        if isinstance(item, dict):
            out.append({
                "name": str(item.get("name") or f"权限表 {idx + 1}")[:64],
                "text": str(item.get("text") or ""),
            })
        else:
            out.append({"name": f"权限表 {idx + 1}", "text": str(item)})
    return out[:20]


def _normalize_entry(raw: dict[str, Any], fallback_id: str = "") -> dict[str, Any]:
    policies = _normalize_policies(raw.get("policies"))
    assets = raw.get("assets")
    if not isinstance(assets, list):
        assets = []
    regions = raw.get("regions")
    if not isinstance(regions, list):
        regions = []
    parsed = parse_policy_documents([p["text"] for p in policies])
    vendor = str(raw.get("vendor") or "aliyun").strip().lower()
    return {
        "id": str(raw.get("id") or fallback_id or new_id("rc")),
        "name": str(raw.get("name") or "")[:64],
        "vendor": vendor if vendor in VENDORS else "aliyun",
        "enabled": bool(raw.get("enabled", True)),
        "region": str(raw.get("region") or "")[:32],
        "regions": [str(r)[:32] for r in regions][:50],
        "note": str(raw.get("note") or "")[:500],
        "access_key_id": str(raw.get("access_key_id") or "")[:256],
        "access_key_secret": str(raw.get("access_key_secret") or "")[:256],
        "policies": policies,
        "assets": [str(a) for a in assets][:64],
        "allow": parsed["allow"],
        "policy_errors": parsed["errors"],
    }


def _extract_regions(data: dict[str, Any]) -> list[str]:
    """从地域发现响应里宽松提取 RegionId 列表。"""
    found: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key in ("RegionId", "regionId", "Region", "region"):
                val = node.get(key)
                if isinstance(val, str) and val and val not in found:
                    found.append(val)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(data.get("Regions") or data.get("regions") or data)
    return found


def run_connection_test(entry: dict[str, Any], *,
                        fetch: Callable[[str], tuple[int, bytes]] | None = None) -> dict[str, Any]:
    """连接测试：测凭据、发现地域、按本地权限表试探云端能力。不落库、不改配置。"""
    e = _normalize_entry(entry)
    if not e["access_key_id"] or not e["access_key_secret"]:
        raise RamError("not_configured", "缺少 AccessKey")
    client = AliyunRpcClient(e["access_key_id"], e["access_key_secret"],
                             region=e["region"], fetch=fetch)
    result: dict[str, Any] = {
        "credential_ok": False,
        "regions": [],
        "region_used": e["region"],
        "capabilities": {"checked": 0, "allowed": [], "denied": [], "errors": {}},
    }

    # 1) 凭据 + 地域发现：任一非鉴权失败都说明签名可用
    for product, version, action in REGION_DISCOVERY.get(e["vendor"], REGION_DISCOVERY["aliyun"]):
        try:
            data = client.request(product, version, action, {})
            result["credential_ok"] = True
            regions = _extract_regions(data)
            if regions:
                result["regions"] = regions[:50]
                if not result["region_used"]:
                    result["region_used"] = regions[0]
                break
        except RamError as exc:
            if exc.code in ("auth_failed", "network", "bad_region"):
                result["auth_error"] = exc.message
                raise
            # denied / api_error 均说明请求已通过签名与鉴权栈
            result["credential_ok"] = True
    if not result["credential_ok"]:
        raise RamError("auth_failed", "凭据校验未通过")

    # 2) 云端能力：按本地权限表的只读动作逐个试探（只读、有上限）
    allowed: list[str] = []
    denied: list[str] = []
    errors: dict[str, str] = {}
    seen: set[str] = set()
    probe_params = {"RegionId": result["region_used"]} if result["region_used"] else {}
    for key in e["allow"]:
        if "*" in key or ":" not in key or key in seen:
            continue
        product, action = key.split(":", 1)
        if not is_read_action(action):
            continue
        seen.add(key)
        if len(seen) > CAPABILITY_PROBE_CAP:
            break
        try:
            client.request(product, PRODUCT_VERSIONS.get(product, ""), action, probe_params)
            allowed.append(key)
        except RamError as exc:
            if exc.code == "denied":
                denied.append(key)
            else:
                errors[key] = exc.code
    result["capabilities"] = {
        "checked": len(seen), "allowed": allowed, "denied": denied, "errors": errors,
    }
    return result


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
        ak, sk = entry["access_key_id"], entry["access_key_secret"]
        region = entry["region"] or (entry["regions"][0] if entry["regions"] else "")
        if not ak or not sk:
            return None
        key = (ak, sk, region)
        if key not in self._built:
            self._built = {key: AliyunRpcClient(ak, sk, region=region)}
        return self._built[key]

    # ---- 选择（云操作必须明确目标账户）----

    def pick(self, connection: str) -> dict[str, Any]:
        conns = self.connections()
        if not conns:
            raise RamError("not_configured", "未配置任何 RAM 接入")
        if not connection:
            raise RamError("connection_required", "云操作必须明确目标接入账户",
                           {"connections": [c["name"] for c in conns]})
        for c in conns:
            if c["id"] == connection or c["name"] == connection:
                return c
        raise RamError("connection_not_found", f"找不到接入 {connection}",
                       {"connections": [c["name"] for c in conns]})

    # ---- 能力面 ----

    def capabilities(self) -> dict[str, Any]:
        conns = []
        for c in self.connections():
            conns.append({
                "id": c["id"],
                "name": c["name"],
                "vendor": c["vendor"],
                "enabled": c["enabled"],
                "region": c["region"] or (c["regions"][0] if c["regions"] else ""),
                "regions": c["regions"],
                "note": c["note"],
                "assets": c["assets"],
                "policies": [{"name": p["name"], "actions": self._policy_actions(p["text"])} for p in c["policies"]],
                "effective_actions": list(c["allow"]),
                "policy_errors": c["policy_errors"],
                "ready": bool(c["access_key_id"] and c["access_key_secret"] and self._get_client(c)),
            })
        return {"connections": conns}

    @staticmethod
    def _policy_actions(text: str) -> list[str]:
        parsed = parse_policy_documents([text])
        return parsed["allow"]

    # ---- 调用门 ----

    def call(self, product: str, action: str, params: dict[str, Any] | None = None, *,
             version: str = "", readonly_ctx: bool = False,
             connection: str = "") -> dict[str, Any]:
        entry = self.pick(connection)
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
                           "只读上下文只允许只读动作（List/Describe/Get/Query/Head）",
                           {"action": key})
        ver = version or PRODUCT_VERSIONS.get(product) or ""
        if not ver:
            raise RamError("unknown_product", f"未知产品 {product}，请显式给 version",
                           {"product": product})
        data = client.request(product, ver, action, params)
        return {"ok": True, "action": key, "connection": entry["name"], "data": data}
