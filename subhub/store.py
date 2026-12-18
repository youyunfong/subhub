"""节点库：SQLite 持久化，凭据用 Windows DPAPI 加密存储。

非 Windows 或 DPAPI 不可用时回退为带前缀的 base64 明文存储。
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import sqlite3
import sys
import time
from typing import Any

from .model import Node

# ---------------------------------------------------------------------------
# 凭据加密：Windows DPAPI（ctypes 调 crypt32），不可用时回退 base64。
# ---------------------------------------------------------------------------

_DPAPI_PREFIX = b"dpapi:"
_B64_PREFIX = b"b64:"

_dpapi_available: bool | None = None


def _dpapi_libraries() -> tuple[ctypes.CDLL, ctypes.CDLL] | None:
    """返回 (crypt32, kernel32)，非 Windows 平台返回 None。"""
    if sys.platform != "win32":
        return None
    try:
        return ctypes.WinDLL("crypt32"), ctypes.WinDLL("kernel32")
    except OSError:  # pragma: no cover - 依赖系统 DLL，罕见路径
        return None


class _DATA_BLOB(ctypes.Structure):
    """DPAPI 用的 DATA_BLOB 结构。"""

    _fields_ = [
        ("cbData", ctypes.c_ulong),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _protect(data: bytes) -> bytes | None:
    """调用 CryptProtectData 加密，失败返回 None。"""
    libs = _dpapi_libraries()
    if libs is None:
        return None
    crypt32, kernel32 = libs
    buf = ctypes.create_string_buffer(data)
    blob_in = _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = _DATA_BLOB()
    ok = crypt32.CryptProtectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    )
    if not ok:
        return None
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _unprotect(data: bytes) -> bytes | None:
    """调用 CryptUnprotectData 解密，失败返回 None。"""
    libs = _dpapi_libraries()
    if libs is None:
        return None
    crypt32, kernel32 = libs
    buf = ctypes.create_string_buffer(data)
    blob_in = _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = _DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    )
    if not ok:
        return None
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def encrypt_credential(value: str | None) -> str | None:
    """加密单个凭据为可入库字符串；None 返回 None。

    DPAPI 可用输出 "dpapi:<base64>"，否则回退 "b64:<base64>"。
    """
    global _dpapi_available
    if value is None:
        return None
    raw = value.encode("utf-8")
    if _dpapi_available is not False:
        enc = _protect(raw)
        if enc is not None:
            _dpapi_available = True
            return (_DPAPI_PREFIX + base64.b64encode(enc)).decode("ascii")
        _dpapi_available = False
    return (_B64_PREFIX + base64.b64encode(raw)).decode("ascii")


def decrypt_credential(stored: str | None) -> str | None:
    """解密 encrypt_credential 的产物；None 返回 None。

    按前缀识别存储方式；解密失败按原始字符串返回，便于排障。
    """
    if stored is None:
        return None
    if not isinstance(stored, str):
        return str(stored)
    if stored.startswith("b64:"):
        return base64.b64decode(stored[4:].encode("ascii")).decode("utf-8")
    if stored.startswith("dpapi:"):
        dec = _unprotect(base64.b64decode(stored[6:].encode("ascii")))
        if dec is None:
            return stored
        return dec.decode("utf-8")
    # 无前缀的旧数据/手工数据，原样返回
    return stored


# ---------------------------------------------------------------------------
# SQLite 存储
# ---------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
    fingerprint     TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    protocol        TEXT NOT NULL,
    server          TEXT NOT NULL,
    port            INTEGER NOT NULL,
    username        TEXT,
    password        TEXT,
    extra           TEXT NOT NULL DEFAULT '{}',
    first_seen      REAL NOT NULL,
    last_alive      REAL,
    avg_latency_ms  INTEGER,
    fail_streak     INTEGER NOT NULL DEFAULT 0,
    sources         TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS removals (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint      TEXT NOT NULL,
    name             TEXT,
    removed_at       REAL NOT NULL,
    fail_count       INTEGER,
    last_latency_ms  INTEGER,
    reason           TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class Store:
    """节点库：per-Store 持久 SQLite 连接。"""

    def __init__(self, db_path: str) -> None:
        """打开（或创建）db_path 指定的 SQLite 库并建表。"""
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._conn = sqlite3.connect(db_path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    # -- 内部工具 -----------------------------------------------------------

    @staticmethod
    def _row_to_node(row: sqlite3.Row) -> Node:
        """把一行 nodes 记录还原为 Node（含凭据解密）。"""
        return Node(
            name=row["name"],
            protocol=row["protocol"],
            server=row["server"],
            port=row["port"],
            username=decrypt_credential(row["username"]),
            password=decrypt_credential(row["password"]),
            extra=json.loads(row["extra"]),
            fingerprint=row["fingerprint"],
            first_seen=row["first_seen"],
            last_alive=row["last_alive"],
            avg_latency_ms=row["avg_latency_ms"],
            fail_streak=row["fail_streak"],
            sources=json.loads(row["sources"]),
        )

    @staticmethod
    def _node_values(node: Node) -> tuple:
        """把 Node 展开为 INSERT/UPDATE 用的参数元组（凭据加密）。"""
        return (
            node.fingerprint,
            node.name,
            node.protocol,
            node.server,
            node.port,
            encrypt_credential(node.username),
            encrypt_credential(node.password),
            json.dumps(node.extra, ensure_ascii=False),
            node.first_seen,
            node.last_alive,
            node.avg_latency_ms,
            node.fail_streak,
            json.dumps(node.sources, ensure_ascii=False),
        )

    # -- 节点 CRUD ----------------------------------------------------------

    def upsert(self, node: Node) -> None:
        """插入或更新节点。

        指纹相同（同库内已存在）时合并 sources（旧∪新去重），
        其余字段以传入的新 Node 覆盖旧值。
        """
        existing = self.get(node.fingerprint)
        if existing is not None:
            node.sources = list(dict.fromkeys(existing.sources + node.sources))
            node.first_seen = existing.first_seen  # 首见时间不随更新重置
        self._conn.execute(
            """
            INSERT INTO nodes (fingerprint, name, protocol, server, port,
                               username, password, extra, first_seen,
                               last_alive, avg_latency_ms, fail_streak, sources)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(fingerprint) DO UPDATE SET
                name=excluded.name, protocol=excluded.protocol,
                server=excluded.server, port=excluded.port,
                username=excluded.username, password=excluded.password,
                extra=excluded.extra, first_seen=excluded.first_seen,
                last_alive=excluded.last_alive,
                avg_latency_ms=excluded.avg_latency_ms,
                fail_streak=excluded.fail_streak, sources=excluded.sources
            """,
            self._node_values(node),
        )
        self._conn.commit()

    def get(self, fingerprint: str) -> Node | None:
        """按指纹取节点，不存在返回 None。"""
        row = self._conn.execute(
            "SELECT * FROM nodes WHERE fingerprint = ?", (fingerprint,)
        ).fetchone()
        return None if row is None else self._row_to_node(row)

    def fingerprint_by_name(self, name: str) -> str | None:
        """按节点名查指纹，不存在返回 None（测活结果按 name 回写延迟用）。"""
        row = self._conn.execute(
            "SELECT fingerprint FROM nodes WHERE name = ?", (name,)
        ).fetchone()
        return None if row is None else row[0]

    def all(self) -> list[Node]:
        """返回全部节点，按 name 排序便于展示稳定。"""
        rows = self._conn.execute("SELECT * FROM nodes ORDER BY name").fetchall()
        return [self._row_to_node(r) for r in rows]

    def remove(self, fingerprint: str, reason: dict) -> None:
        """删除节点并把删除记录写入 removals 表。"""
        node = self.get(fingerprint)
        self._conn.execute(
            "DELETE FROM nodes WHERE fingerprint = ?", (fingerprint,)
        )
        self._conn.execute(
            """
            INSERT INTO removals (fingerprint, name, removed_at,
                                   fail_count, last_latency_ms, reason)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                fingerprint,
                node.name if node else None,
                time.time(),
                node.fail_streak if node else None,
                node.avg_latency_ms if node else None,
                json.dumps(reason, ensure_ascii=False),
            ),
        )
        self._conn.commit()

    def removed_history(self) -> list[dict]:
        """返回删除历史，按时间倒序。"""
        rows = self._conn.execute(
            """
            SELECT fingerprint, name, removed_at, fail_count,
                   last_latency_ms, reason
            FROM removals ORDER BY removed_at DESC
            """
        ).fetchall()
        result = []
        for r in rows:
            item = dict(r)
            item["reason"] = json.loads(item["reason"] or "{}")
            result.append(item)
        return result

    # -- 健康度 ------------------------------------------------------------

    def record_failure(self, fingerprint: str) -> None:
        """记一次失败：fail_streak + 1。"""
        self._conn.execute(
            "UPDATE nodes SET fail_streak = fail_streak + 1 WHERE fingerprint = ?",
            (fingerprint,),
        )
        self._conn.commit()

    def record_success(self, fingerprint: str, latency_ms: int) -> None:
        """记一次成功：fail_streak 清零、更新 last_alive、avg_latency 滑动平均。"""
        node = self.get(fingerprint)
        if node is None:
            return
        if node.avg_latency_ms is None:
            avg = int(latency_ms)
        else:
            avg = int(round((node.avg_latency_ms + latency_ms) / 2))
        self._conn.execute(
            """
            UPDATE nodes SET fail_streak = 0, last_alive = ?, avg_latency_ms = ?
            WHERE fingerprint = ?
            """,
            (time.time(), avg, fingerprint),
        )
        self._conn.commit()

    # -- meta KV -----------------------------------------------------------

    def set_meta(self, key: str, value: Any) -> None:
        """写 meta 键值（value 任意可 JSON 化对象）。"""
        self._conn.execute(
            """
            INSERT INTO meta (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, json.dumps(value, ensure_ascii=False)),
        )
        self._conn.commit()

    def get_meta(self, key: str, default: Any = None) -> Any:
        """读 meta 键值，不存在返回 default。"""
        row = self._conn.execute(
            "SELECT value FROM meta WHERE key = ?", (key,)
        ).fetchone()
        return default if row is None else json.loads(row["value"])

    # -- last_checkup 便捷存取 ----------------------------------------------

    def set_last_checkup(self, ts: float) -> None:
        """记录最近一次巡检时间戳。"""
        self.set_meta("last_checkup", ts)

    def get_last_checkup(self) -> float | None:
        """读取最近一次巡检时间戳，从未巡检返回 None。"""
        return self.get_meta("last_checkup")

    def close(self) -> None:
        """关闭底层连接。"""
        self._conn.close()
