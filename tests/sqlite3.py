"""让外部子进程（如 Node 测试拉起的 python）在标准库 sqlite3 被策略拦截时可用。

通过 PYTHONPATH=tests 注入；正常环境请勿把 tests 目录放进 PYTHONPATH，
否则会遮蔽标准库 sqlite3。
"""
from _sqlite3_shim import *  # noqa: F401,F403
from _sqlite3_shim import Row, Connection, Cursor, connect  # noqa: F401
