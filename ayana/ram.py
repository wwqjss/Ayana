"""阿里云 RAM 接入：能力随授权伸缩（对齐 SSH 语义）。

- 边界 = RAM 策略本身（操作者授多少用多少），凭证只进 secrets.json / AYANA_* 环境变量。
- 备注（note）是操作者声明；接入探测（probe）用固定只读清单校准「实际能查什么」，
  两者并列展示，agent 只在能力清单内行动，无权限直接返回 denied，不撞不重试。
- 写动作不进探测；操作者在 ram.allow 里声明后即可用（ram.exec 走审批留痕）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import uuid4

from .db import Database

PROBE_META_KEY = "ram_probe"


class RamError(Exception):
    def __init__(self, code: str, message: str = "", detail: dict | None = None):
        self.code = code
        self.message = message or code
        self.detail = detail if isinstance(detail, dict) else {}
        super().__init__(self.message)


@dataclass(frozen=True)
class RamAction:
    product: str
    version: str
    action: str

    @property
    def key(self) -> str:
        return f"{self.product}:{self.action}"


# 接入探测只读清单（只读、便宜、覆盖面够诊断）
READ_PROBE_ACTIONS: tuple[RamAction, ...] = (
    RamAction("ecs", "2014-05-26", "DescribeInstances"),
    RamAction("ecs", "2014-05-26", "DescribeInstanceStatus"),
    RamAction("ecs", "2014-05-26", "DescribeSecurityGroups"),
    RamAction("ecs", "2014-05-26", "DescribeDisks"),
    RamAction("ram", "2015-05-01", "GetUser"),
)

# 产品默认 API 版本（action 未显式给 version 时用）
PRODUCT_VERSIONS: dict[str, str] = {
    "ecs": "2014-05-26",
    "ram": "2015-05-01",
    "vpc": "2016-04-28",
    "rds": "2014-08-15",
    "cms": "2019-01-01",
    "slb": "2014-05-15",
}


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
    """能力随授权伸缩的 RAM 面：声明（note/allow）+ 探测（校准）+ 门（清单外不放行）。"""

    def __init__(self, client: AliyunRpcClient | None, db: Database | None = None, *,
                 note: str = "", allow: tuple[str, ...] = (), enabled: bool = True):
        self.client = client
        self.db = db
        self.note = note
        self.allow = tuple(allow)
        self.enabled = enabled

    @classmethod
    def from_config(cls, cfg: dict[str, Any], db: Database | None = None) -> "RamAccess":
        ram = cfg.get("ram") or {}
        if not isinstance(ram, dict):
            ram = {}
        enabled = bool(ram.get("enabled"))
        # 凭据走扁平 SECRET_KEYS（secrets.json / AYANA_* 环境变量），不放 config.json
        ak = str(ram.get("access_key_id") or cfg.get("ram_access_key_id") or "")
        sk = str(ram.get("access_key_secret") or cfg.get("ram_access_key_secret") or "")
        client = None
        if enabled and ak and sk:
            client = AliyunRpcClient(ak, sk, region=str(ram.get("region") or ""))
        return cls(
            client, db,
            note=str(ram.get("note") or ""),
            allow=tuple(str(a) for a in (ram.get("allow") or []) if str(a).strip()),
            enabled=enabled,
        )

    # ---- 能力面 ----

    def _probe_result(self) -> dict[str, Any]:
        if not self.db:
            return {}
        row = self.db.query_one("SELECT value FROM meta WHERE key=?", (PROBE_META_KEY,))
        try:
            data = json.loads(row["value"]) if row and row["value"] else {}
        except (TypeError, ValueError, json.JSONDecodeError):
            data = {}
        return data if isinstance(data, dict) else {}

    def effective_actions(self) -> list[str]:
        if self.allow:
            return list(self.allow)
        probe = self._probe_result()
        return list(probe.get("allowed") or [])

    def capabilities(self) -> dict[str, Any]:
        probe = self._probe_result()
        return {
            "enabled": self.enabled and self.client is not None,
            "note": self.note,
            "declared_allow": list(self.allow),
            "effective_actions": self.effective_actions(),
            "probe": {
                "allowed": list(probe.get("allowed") or []),
                "denied": list(probe.get("denied") or []),
                "probed_at": probe.get("probed_at") or 0,
            },
        }

    def probe(self) -> dict[str, Any]:
        """接入探测：跑一遍固定只读清单，落库当校准事实。"""
        if not self.client:
            raise RamError("not_configured", "RAM 凭据未配置")
        allowed: list[str] = []
        denied: list[str] = []
        errors: dict[str, str] = {}
        for act in READ_PROBE_ACTIONS:
            try:
                self.client.request(act.product, act.version, act.action, {"PageSize": 1})
                allowed.append(act.key)
            except RamError as exc:
                if exc.code == "denied":
                    denied.append(act.key)
                else:
                    errors[act.key] = exc.code
        result = {
            "allowed": allowed,
            "denied": denied,
            "errors": errors,
            "probed_at": datetime.now(timezone.utc).timestamp(),
        }
        if self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                (PROBE_META_KEY, json.dumps(result, ensure_ascii=False)),
            )
        return result

    # ---- 调用门 ----

    def call(self, product: str, action: str, params: dict[str, Any] | None = None, *,
             version: str = "", readonly_ctx: bool = False) -> dict[str, Any]:
        if not self.enabled or not self.client:
            raise RamError("not_configured", "RAM 未启用或缺凭据")
        key = f"{product}:{action}"
        effective = self.effective_actions()
        if key not in effective:
            raise RamError(
                "not_in_capabilities",
                f"{key} 不在能力清单内，不执行",
                {"effective_actions": effective, "note": self.note},
            )
        if readonly_ctx and key not in {a.key for a in READ_PROBE_ACTIONS}:
            raise RamError("readonly_rejects_write",
                           "只读上下文只允许探测清单内的只读动作",
                           {"action": key})
        ver = version or PRODUCT_VERSIONS.get(product) or ""
        if not ver:
            raise RamError("unknown_product", f"未知产品 {product}，请显式给 version",
                           {"product": product})
        data = self.client.request(product, ver, action, params)
        return {"ok": True, "action": key, "data": data}
