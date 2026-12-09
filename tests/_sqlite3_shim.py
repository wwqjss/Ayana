"""本地验证用 sqlite3 垫片：基于 apsw，模拟标准库 sqlite3 的最小 API 面。

仅当标准库 _sqlite3 扩展在本机被应用控制策略拦截时，由 conftest / 冒烟脚本安装。
不参与发行；线上仍使用标准库 sqlite3。
"""
from __future__ import annotations

import apsw

# 透传异常类型与常量
Error = apsw.Error
DatabaseError = getattr(apsw, "Error", Exception)
IntegrityError = getattr(apsw, "ConstraintError", Exception)
OperationalError = apsw.ReadOnlyError if hasattr(apsw, "ReadOnlyError") else apsw.SQLError
# 用 SQLError 的具体子类更贴近语义
OperationalError = getattr(apsw, "BusyError", OperationalError)
ProgrammingError = getattr(apsw, "SQLError", Exception)
Warning = Exception

PARSE_DECLTYPES = 1
PARSE_COLNAMES = 2
version = apsw.apswversion()
sqlite_version = apsw.sqlitelibversion()


class Row:
    __slots__ = ("_names", "_vals")

    def __init__(self, cursor_or_names, vals):
        if isinstance(cursor_or_names, (list, tuple)):
            names = list(cursor_or_names)
        else:
            try:
                names = [d[0] for d in cursor_or_names.getdescription()]
            except Exception:
                names = [str(i) for i in range(len(vals))]
        self._names = names
        self._vals = tuple(vals)

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._vals[key]
        try:
            return self._vals[self._names.index(key)]
        except ValueError:
            raise IndexError(key) from None

    def keys(self):
        return list(self._names)

    def __iter__(self):
        return iter(self._vals)

    def __len__(self):
        return len(self._vals)

    def __eq__(self, other):
        if isinstance(other, Row):
            return self._vals == other._vals
        return NotImplemented

    def __hash__(self):
        return hash(self._vals)

    def __repr__(self):
        return f"<Row {dict(zip(self._names, self._vals))}>"


class Cursor:
    def __init__(self, conn: "Connection"):
        self._conn = conn
        self._cur = conn._raw.cursor()
        self._result = None
        self._rowcount = -1
        self._lastrowid = None

    def execute(self, sql: str, params=()):
        bindings = self._conn._bindings(params)
        self._result = None
        self._rowcount = -1
        # 模拟 stdlib sqlite3 的隐式事务：DML 在无事务时自动 BEGIN
        head = sql.lstrip()[:6].upper()
        if head in ("INSERT", "UPDATE", "DELETE", "REPLACE") and not self._conn._raw.in_transaction:
            self._conn._raw.cursor().execute("BEGIN")
        self._cur.execute(sql, bindings)
        self._result = self._cur
        try:
            self._lastrowid = self._conn._raw.execute("SELECT last_insert_rowid()").fetchone()[0]
            self._rowcount = self._conn._raw.changes()
        except Exception:
            pass
        return self

    def executemany(self, sql: str, seq):
        for params in seq:
            self.execute(sql, params)
        return self

    def fetchone(self):
        if self._result is None:
            return None
        try:
            row = next(self._result)
        except StopIteration:
            return None
        return self._conn._wrap_row(self._cur, row)

    def fetchall(self):
        out = []
        if self._result is None:
            return out
        for row in self._result:
            out.append(self._conn._wrap_row(self._cur, row))
        return out

    def __iter__(self):
        while True:
            row = self.fetchone()
            if row is None:
                return
            yield row

    @property
    def lastrowid(self):
        return self._lastrowid

    @property
    def rowcount(self):
        return self._rowcount

    @property
    def description(self):
        try:
            return [(d,) + (None,) * 6 for d in self._cur.getdescription()]
        except Exception:
            return None

    def close(self):
        try:
            self._cur.close()
        except Exception:
            pass


class Connection:
    def __init__(self, raw: apsw.Connection, uri: bool = False):
        self._raw = raw
        self.row_factory = None

    # -- helpers --
    @staticmethod
    def _bindings(params):
        if params is None:
            return ()
        if isinstance(params, dict):
            return params
        return tuple(params)

    def _wrap_row(self, cur, row):
        if self.row_factory is not None:
            return self.row_factory(cur, row)
        return tuple(row)

    def cursor(self) -> Cursor:
        return Cursor(self)

    def execute(self, sql: str, params=()) -> Cursor:
        cur = self.cursor()
        return cur.execute(sql, params)

    def executescript(self, sql: str):
        # 与 stdlib 一致：隐式提交后顺序执行
        try:
            self._raw.executescript(sql)
        except AttributeError:
            for stmt in sql.split(";"):
                if stmt.strip():
                    self._raw.cursor().execute(stmt)
        return self

    def commit(self):
        # apsw.Connection 无 commit()/rollback()，需显式执行 SQL 结束事务。
        if self._raw.in_transaction:
            self._raw.execute("COMMIT")

    def rollback(self):
        if self._raw.in_transaction:
            self._raw.execute("ROLLBACK")

    def close(self):
        try:
            self._raw.close(True)
        except Exception:
            pass

    def backup(self, target: "Connection"):
        """stdlib 语义：self（源）→ target（目标）。"""
        with target._raw.backup("main", self._raw, "main") as handle:
            handle.step(-1)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if exc[0] is None:
            self.commit()
        else:
            self.rollback()
        return False

    @property
    def total_changes(self) -> int:
        try:
            return int(self._raw.total_changes())
        except Exception:
            return 0

    # in_transaction 跟随 apsw
    @property
    def in_transaction(self) -> bool:
        return bool(self._raw.in_transaction)

    @in_transaction.setter
    def in_transaction(self, value) -> None:
        pass


class _ConnProxy(Connection):
    pass


def connect(database, timeout=5.0, detect_types=0, isolation_level="", check_same_thread=True, factory=None, uri=False, *args, **kwargs):
    path = str(database)
    flags = apsw.SQLITE_OPEN_READWRITE | apsw.SQLITE_OPEN_CREATE
    if path.startswith("file:"):
        # file:/path or file:///path or file:///C:/path (Windows)
        rest = path[5:].split("?")[0]
        if "mode=ro" in path:
            flags = apsw.SQLITE_OPEN_READONLY
        if rest.startswith("///"):
            rest = rest[2:]  # keep single leading slash; /C:/... works on Windows
        path = rest
    raw = apsw.Connection(path, flags=flags)
    raw.setbusytimeout(int(timeout * 1000) if timeout else 5000)
    conn = Connection(raw)
    return conn


def register_adapter(typ, adapter):
    pass


def register_converter(typ, converter):
    pass
