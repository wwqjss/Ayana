"""只读运行时信息与版本检查（Web 设置中心）。

秘密与执行权限刻意不在此模块。提示词版本化设置已随 Agent 功能移除。
"""
from __future__ import annotations

import asyncio
import json
import re

PROJECT_URL = "https://github.com/wwqjss/Ayana"
RELEASE_URL = "https://api.github.com/repos/wwqjss/Ayana/releases/latest"


def _version(value: str) -> tuple[int, ...] | None:
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", value or "")
    return tuple(map(int, match.groups())) if match else None


async def check_update(current_version: str) -> dict:
    """Query a fixed public GitHub endpoint; never install or execute an update."""
    import aiohttp

    fixed = {"current_version": current_version, "project_url": PROJECT_URL}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as client:
            async with client.get(RELEASE_URL, headers={"Accept": "application/vnd.github+json", "User-Agent": "Ayana-update-check"}, allow_redirects=False) as response:
                if response.status == 404: return {"ok": True, "result": "no_release", "message": "项目尚未发布正式版本，可在项目地址查看最新进展。", **fixed}
                if response.status != 200: return {"ok": False, "error": "update_check_failed", "message": "暂时无法检查更新，请稍后重试或打开项目地址。", **fixed}
                try: raw = await response.content.readexactly(65537)
                except asyncio.IncompleteReadError as error: raw = error.partial
                if len(raw) > 65536: raise ValueError()
                data = json.loads(raw)
                if not isinstance(data, dict) or not isinstance(data.get("tag_name"), str): raise ValueError()
                latest = data["tag_name"][:80]
                a, b = _version(current_version), _version(latest)
                available = b > a if a is not None and b is not None else None
                result = "available" if available is True else "up_to_date" if available is False else "version_unknown"
                message = "发现新版本，可打开项目地址查看更新说明。" if available is True else "当前已是最新正式版本。" if available is False else "已查到正式版本，请在项目地址核对当前版本。"
                return {"ok": True, "result": result, "latest_version": latest, "update_available": available, "message": message, **fixed}
    except Exception:
        return {"ok": False, "error": "update_check_failed", "message": "暂时无法检查更新，请稍后重试或打开项目地址。", **fixed}
