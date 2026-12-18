"""merger.py 测试：merge 去重、apply 落库与备份、proxy 往返。"""

import json
import os
import tempfile
from pathlib import Path

import pytest

from nodesift.merger import (
    MergeDiff,
    apply_merge,
    merge,
    node_to_mihomo_proxy,
    snapshot_nodes,
)
from nodesift.model import Node, node_from_mihomo_proxy
from nodesift.store import Store


def make_proxy(
    name: str = "node-1",
    server: str = "hk.example.com",
    port: int = 443,
    type_: str = "vless",
    uuid: str = "11111111-2222-3333-4444-555555555555",
) -> dict:
    """构造一个典型 vless proxy dict。"""
    return {
        "name": name,
        "type": type_,
        "server": server,
        "port": port,
        "uuid": uuid,
        "tls": True,
        "servername": "cdn.example.com",
    }


@pytest.fixture()
def store() -> Store:
    """每个测试独立的临时 SQLite 库。"""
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


@pytest.fixture()
def data_dir(tmp_path: Path) -> Path:
    """备份目录用 pytest tmp_path，不污染仓库 data/。"""
    return tmp_path / "data"


# -- node_to_mihomo_proxy 往返 -----------------------------------------------


def test_proxy_roundtrip_all_fields():
    """Node -> proxy -> Node 全字段一致（含 extra 平铺）。"""
    proxy = {
        "name": "🇭🇰 HK-01 | vless",
        "type": "vless",
        "server": "hk1.example.com",
        "port": 443,
        "uuid": "uuid-abc",
        "tls": True,
        "servername": "sni.example.com",
        "reality-opts": {"public-key": "pbk-1", "short-id": "sid-1"},
        "network": "ws",
        "ws-opts": {"path": "/ws", "headers": {"Host": "ws.example.com"}},
    }
    node = node_from_mihomo_proxy(proxy, source="sub_a")
    back = node_to_mihomo_proxy(node)
    restored = node_from_mihomo_proxy(back, source="sub_a")
    assert restored.name == node.name
    assert restored.protocol == node.protocol
    assert restored.server == node.server
    assert restored.port == node.port
    assert restored.username == node.username
    assert restored.password == node.password
    assert restored.extra == node.extra
    assert restored.fingerprint == node.fingerprint
    # extra 平铺回来的 dict 与原 proxy 等价
    assert back == proxy


def test_proxy_roundtrip_none_credentials():
    """username/password 为 None 时不输出对应键。"""
    node = Node(
        name="anon",
        protocol="ss",
        server="a.com",
        port=8388,
        username=None,
        password="pw",
        extra={"cipher": "aes-256-gcm"},
    )
    proxy = node_to_mihomo_proxy(node)
    assert "username" not in proxy
    assert proxy["password"] == "pw"
    restored = node_from_mihomo_proxy(proxy, source="s")
    assert restored.username is None
    assert restored.password == "pw"
    assert restored.extra == {"cipher": "aes-256-gcm"}


# -- merge 去重 ---------------------------------------------------------------


def test_merge_new_nodes_all_added(store: Store):
    """全新节点全部进 added。"""
    diff = merge(store, [make_proxy(), make_proxy(name="node-2", server="jp.example.com")], "sub_a")
    assert diff.added_names == ["node-1", "node-2"]
    assert diff.skipped_names == []
    assert diff.source == "sub_a"
    assert len(diff.added_nodes) == 2


def test_merge_skips_existing_fingerprint(store: Store, data_dir: Path):
    """库里已有同指纹节点时跳过并记名。"""
    diff = merge(store, [make_proxy()], "sub_a")
    apply_merge(store, diff, [make_proxy()], "sub_a", data_dir=data_dir)

    again = merge(store, [make_proxy(name="renamed")], "sub_b")
    assert again.added_names == []
    assert again.skipped_names == ["renamed"]


def test_merge_dedup_within_batch(store: Store):
    """同批内同指纹（名字不同）只记一次 added，重复的进 skipped。"""
    proxies = [
        make_proxy(name="dup-a"),
        make_proxy(name="dup-b"),
        make_proxy(name="other", server="other.example.com"),
    ]
    diff = merge(store, proxies, "sub_a")
    assert diff.added_names == ["dup-a", "other"]
    assert diff.skipped_names == ["dup-b"]


def test_merge_empty_nodes(store: Store):
    """空输入不产生任何差异。"""
    diff = merge(store, [], "sub_a")
    assert diff.added_names == []
    assert diff.skipped_names == []


def test_merge_overwrite_preserves_health_and_merges_extra(
    store: Store, data_dir: Path
):
    """覆盖模式：保留健康状态/first_seen，extra 旧字段打底新字段叠加，sources 合并。"""
    old = make_proxy(name="old-name")
    diff0 = merge(store, [old], "sub_a")
    apply_merge(store, diff0, [old], "sub_a", data_dir=data_dir)
    fp = store.all()[0].fingerprint
    store.record_success(fp, 100)
    store.record_failure(fp)
    before = store.get(fp)
    assert before.fail_streak == 1
    assert before.avg_latency_ms == 100
    assert before.last_alive is not None

    # 同指纹（同 server/port/type/uuid）但换名、新增 udp、缺少旧 servername
    incoming = make_proxy(name="new-name")
    incoming.pop("servername")
    incoming["udp"] = True

    diff = merge(store, [incoming], "sub_b", overwrite=True)
    assert diff.added_names == []
    assert diff.skipped_names == []
    assert diff.overwritten_names == ["new-name"]
    apply_merge(store, diff, [incoming], "sub_b", data_dir=data_dir)

    updated = store.get(fp)
    assert updated.name == "new-name"
    assert updated.extra["servername"] == "cdn.example.com"  # 旧字段保留
    assert updated.extra["udp"] is True  # 新字段叠加
    assert updated.fail_streak == 1
    assert updated.avg_latency_ms == 100
    assert updated.last_alive == before.last_alive
    assert updated.first_seen == before.first_seen
    assert updated.sources == ["sub_a", "sub_b"]


def test_merge_overwrite_requires_alive_name(store: Store, data_dir: Path):
    """alive_names 限制：不在名单里的重复节点不覆盖，计入 skipped。"""
    old = make_proxy(name="keep-name")
    diff0 = merge(store, [old], "sub_a")
    apply_merge(store, diff0, [old], "sub_a", data_dir=data_dir)

    incoming = make_proxy(name="dead-name")
    diff = merge(store, [incoming], "sub_b", overwrite=True, alive_names={"other"})
    assert diff.overwritten_names == []
    assert diff.skipped_names == ["dead-name"]
    apply_merge(store, diff, [incoming], "sub_b", data_dir=data_dir)
    assert store.all()[0].name == "keep-name"

    diff2 = merge(
        store, [incoming], "sub_b", overwrite=True, alive_names={"dead-name"}
    )
    assert diff2.overwritten_names == ["dead-name"]
    assert diff2.skipped_names == []


# -- apply_merge 落库与备份 ---------------------------------------------------


def test_apply_merge_writes_added_only(store: Store, data_dir: Path):
    """apply 后库中恰好 added 数量；跳过的不重复写。"""
    proxies = [make_proxy(), make_proxy(name="node-2", server="jp.example.com")]
    diff = merge(store, proxies, "sub_a")
    backup = apply_merge(store, diff, proxies, "sub_a", data_dir=data_dir)

    assert len(store.all()) == 2
    assert backup.exists()
    assert backup.parent == data_dir / "backups"

    # 再来一批：一个旧节点 + 一个新节点
    proxies2 = [make_proxy(), make_proxy(name="node-3", server="us.example.com")]
    diff2 = merge(store, proxies2, "sub_b")
    assert diff2.added_names == ["node-3"]
    assert diff2.skipped_names == ["node-1"]
    apply_merge(store, diff2, proxies2, "sub_b", data_dir=data_dir)
    assert len(store.all()) == 3


def test_apply_merge_backup_snapshot(store: Store, data_dir: Path):
    """备份文件是 apply 前的库快照，json 可读且内容正确。"""
    # 先放一个存量节点
    diff0 = merge(store, [make_proxy(name="old-1")], "sub_a")
    apply_merge(store, diff0, [make_proxy(name="old-1")], "sub_a", data_dir=data_dir)

    # 第二次 apply 前的快照应只含 old-1
    proxies = [make_proxy(name="new-1", server="new.example.com")]
    diff = merge(store, proxies, "sub_b")
    backup = apply_merge(store, diff, proxies, "sub_b", data_dir=data_dir)

    snapshot = json.loads(backup.read_text(encoding="utf-8"))
    assert [n["name"] for n in snapshot] == ["old-1"]
    assert snapshot[0]["server"] == "hk.example.com"


def test_apply_merge_idempotent(store: Store, data_dir: Path):
    """apply 幂等：重复调用同一批不产生重复节点。"""
    proxies = [make_proxy()]
    diff = merge(store, proxies, "sub_a")
    apply_merge(store, diff, proxies, "sub_a", data_dir=data_dir)
    diff_again = merge(store, proxies, "sub_a")
    apply_merge(store, diff_again, proxies, "sub_a", data_dir=data_dir)
    assert len(store.all()) == 1


def test_merge_source_recorded(store: Store, data_dir: Path):
    """source 进 sources 字段。"""
    proxies = [make_proxy()]
    diff = merge(store, proxies, "sub_a")
    apply_merge(store, diff, proxies, "sub_a", data_dir=data_dir)
    node = store.all()[0]
    assert node.sources == ["sub_a"]
