"""pytest 入口：本机标准库 sqlite3 不可用时安装 apsw 垫片（仅测试用）。"""
from __future__ import annotations

import sys
from pathlib import Path

# 允许直接 import ayana 包（不安装）
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _ensure_sqlite() -> None:
    try:
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.execute("SELECT 1")
        conn.close()
        return
    except Exception:
        pass
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import _sqlite3_shim

    sys.modules["sqlite3"] = _sqlite3_shim


_ensure_sqlite()
