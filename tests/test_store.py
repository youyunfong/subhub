"""store.py 测试：upsert 去重、健康度、删除历史、凭据加密往返。"""

import os
import sys
import tempfile

import pytest

from nodesift.model import Node, fingerprint_of
from nodesift.store import (
    Store,
    _B64_PREFIX,
    _DPAPI_PREFIX,
    decrypt_credential,
    encrypt_credential,
)


def make_node(
    server: str = "hk.example.com",
    port: int = 443,
    protocol: str = "vless",
    username: str | None = "user-1",
    password: str | None = "pass-1",
    source: str = "sub_a",
) -> Node:
    """构造测试用 Node，指纹自动计算。"""
    return Node(
        name=f"{protocol}-{server}",
        protocol=protocol,
        server=server,
        port=port,
        username=username,
        password=password,
        extra={"udp": True},
        fingerprint=fingerprint_of(server, port, protocol, username, password),
        sources=[source],
    )


@pytest.fixture()
def store() -> Store:
    """每个测试独立的临时 SQLite 库，测完关闭并清理。"""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    s = Store(path)
    yield s
    s.close()
    for suffix in ("", "-wal", "-shm"):
        try:
            os.remove(path + suffix)
        except OSError:
            pass


# -- 凭据加密 ---------------------------------------------------------------


def test_credential_roundtrip():
    """加密后能解回明文，且输出带存储方式前缀。"""
    for value in ["user-1", "p@ss中文", "x" * 200, ""]:
        enc = encrypt_credential(value)
        assert enc is not None
        assert enc.startswith(
            _DPAPI_PREFIX.decode() if sys.platform == "win32" else "b64:"
        )
        assert decrypt_credential(enc) == value


def test_credential_none_passthrough():
    """None 凭据加密解密后仍是 None。"""
    assert encrypt_credential(None) is None
    assert decrypt_credential(None) is None


def test_b64_fallback_identifiable():
    """b64 前缀的回退值能被识别并正确解出。"""
    import base64

    raw = "plain-value"
    stored = (_B64_PREFIX + base64.b64encode(raw.encode())).decode()
    assert decrypt_credential(stored) == raw


def test_dpapi_ciphertext_not_plaintext():
    """Windows 下密文不应包含明文。"""
    raw = "very-secret-user"
    enc = encrypt_credential(raw)
    assert enc is not None
    if enc.startswith(_DPAPI_PREFIX.decode()):
        assert raw not in enc


# -- upsert / 去重合并 ------------------------------------------------------


def test_upsert_and_get_roundtrip(store: Store):
    """存进去的节点能原样读回（含 extra/sources/凭据）。"""
    node = make_node()
    store.upsert(node)
    got = store.get(node.fingerprint)
    assert got is not None
    assert got.name == node.name
    assert got.protocol == node.protocol
    assert got.server == node.server
    assert got.port == node.port
    assert got.username == "user-1"
    assert got.password == "pass-1"
    assert got.extra == {"udp": True}
    assert got.sources == ["sub_a"]
    assert got.fail_streak == 0
    assert got.avg_latency_ms is None
    assert got.last_alive is None


def test_upsert_merge_sources(store: Store):
    """同指纹不同来源合并 sources，新字段覆盖旧值。"""
    n1 = make_node(source="sub_a")
    n1.name = "old-name"
    store.upsert(n1)
    n2 = make_node(source="sub_b")
    n2.name = "new-name"
    store.upsert(n2)
    got = store.get(n1.fingerprint)
    assert got is not None
    assert got.sources == ["sub_a", "sub_b"]
    assert got.name == "new-name"  # 新覆盖旧
    # 重复来源不产生重复项
    n3 = make_node(source="sub_b")
    store.upsert(n3)
    got = store.get(n1.fingerprint)
    assert got is not None
    assert got.sources == ["sub_a", "sub_b"]


def test_upsert_first_seen_preserved(store: Store):
    """重复 upsert 不重置 first_seen。"""
    n1 = make_node()
    n1.first_seen = 1000.0
    store.upsert(n1)
    n2 = make_node(source="sub_x")
    n2.first_seen = 2000.0
    store.upsert(n2)
    got = store.get(n1.fingerprint)
    assert got is not None
    assert got.first_seen == 1000.0


def test_all_returns_every_node(store: Store):
    """all() 返回全部节点，不同指纹互不覆盖。"""
    store.upsert(make_node(server="a.com"))
    store.upsert(make_node(server="b.com"))
    store.upsert(make_node(server="a.com", port=8443))
    assert len(store.all()) == 3


# -- 健康度 -----------------------------------------------------------------


def test_record_failure_accumulates(store: Store):
    """连续失败 fail_streak 递增。"""
    node = make_node()
    store.upsert(node)
    for expected in (1, 2, 3):
        store.record_failure(node.fingerprint)
        got = store.get(node.fingerprint)
        assert got is not None
        assert got.fail_streak == expected


def test_record_success_resets_and_updates_latency(store: Store):
    """成功后 fail_streak 清零、last_alive 更新、延迟滑动平均。"""
    node = make_node()
    store.upsert(node)
    store.record_failure(node.fingerprint)
    store.record_failure(node.fingerprint)
    before = store.get(node.fingerprint)
    assert before is not None and before.fail_streak == 2

    store.record_success(node.fingerprint, 100)
    got = store.get(node.fingerprint)
    assert got is not None
    assert got.fail_streak == 0
    assert got.avg_latency_ms == 100
    assert got.last_alive is not None

    store.record_success(node.fingerprint, 200)
    got = store.get(node.fingerprint)
    assert got is not None
    assert got.avg_latency_ms == 150  # (100+200)/2


def test_record_success_unknown_fingerprint_no_error(store: Store):
    """对不存在的指纹记成功不报错。"""
    store.record_success("deadbeef", 50)  # 不抛异常即通过


# -- 删除历史 ---------------------------------------------------------------


def test_remove_and_removed_history(store: Store):
    """删除后节点消失，removed_history 有记录且字段完整。"""
    node = make_node()
    store.upsert(node)
    store.record_failure(node.fingerprint)
    store.remove(node.fingerprint, reason={"rule": "fail_streak>=3", "by": "checkup"})

    assert store.get(node.fingerprint) is None
    assert store.all() == []

    history = store.removed_history()
    assert len(history) == 1
    entry = history[0]
    assert entry["fingerprint"] == node.fingerprint
    assert entry["name"] == node.name
    assert entry["fail_count"] == 1
    assert entry["reason"] == {"rule": "fail_streak>=3", "by": "checkup"}
    assert entry["removed_at"] > 0


def test_removed_history_multiple(store: Store):
    """连续删除多个节点，历史倒序完整。"""
    for server in ("a.com", "b.com", "c.com"):
        node = make_node(server=server)
        store.upsert(node)
        store.remove(node.fingerprint, reason={"cause": "dead"})
    history = store.removed_history()
    assert len(history) == 3
    names = [h["name"] for h in history]
    assert set(names) == {"vless-a.com", "vless-b.com", "vless-c.com"}


# -- meta / last_checkup ----------------------------------------------------


def test_meta_kv(store: Store):
    """meta 表 KV 读写与覆盖。"""
    assert store.get_meta("missing", default=None) is None
    store.set_meta("last_checkup", 1234.5)
    assert store.get_meta("last_checkup") == 1234.5
    store.set_meta("last_checkup", 2345.6)
    assert store.get_meta("last_checkup") == 2345.6
    store.set_meta("config", {"a": 1, "中文": "值"})
    assert store.get_meta("config") == {"a": 1, "中文": "值"}


def test_last_checkup_helpers(store: Store):
    """last_checkup 便捷方法走 meta 存取。"""
    assert store.get_last_checkup() is None
    store.set_last_checkup(9999.0)
    assert store.get_last_checkup() == 9999.0
    assert store.get_meta("last_checkup") == 9999.0


# -- None 凭据节点 ----------------------------------------------------------


def test_node_with_none_credentials(store: Store):
    """username/password 均为 None 的节点也能存取。"""
    node = make_node(username=None, password=None, source="sub_anon")
    store.upsert(node)
    got = store.get(node.fingerprint)
    assert got is not None
    assert got.username is None
    assert got.password is None
    # 密文列也确实是 NULL，而非空串
    row = store._conn.execute(
        "SELECT username, password FROM nodes WHERE fingerprint = ?",
        (node.fingerprint,),
    ).fetchone()
    assert row["username"] is None
    assert row["password"] is None


def test_none_vs_empty_credentials_are_same_node(store: Store):
    """None 与空串指纹一致，upsert 后仍是一条记录。"""
    n_none = make_node(username=None, password=None, source="s1")
    n_empty = make_node(username="", password="", source="s2")
    assert n_none.fingerprint == n_empty.fingerprint
    store.upsert(n_none)
    store.upsert(n_empty)
    got = store.get(n_none.fingerprint)
    assert got is not None
    assert got.sources == ["s1", "s2"]


def test_empty_string_credential_roundtrip(store: Store):
    """空串凭据（非 None）也能往返。"""
    node = make_node(username="", password="")
    store.upsert(node)
    got = store.get(node.fingerprint)
    assert got is not None
    assert got.username == ""
    assert got.password == ""


def test_fingerprint_by_name(store):
    node = make_node()
    store.upsert(node)
    assert store.fingerprint_by_name(node.name) == node.fingerprint
    assert store.fingerprint_by_name('不存在') is None
