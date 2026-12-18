"""doctor.py 测试：MockProber 全 mock，验证健康度更新与两连败移除。"""

import os
import tempfile
import time

import pytest

from nodesift.doctor import CheckupReport, is_overdue, run_checkup
from nodesift.model import Node, fingerprint_of
from nodesift.prober import ProbeReport, ProbeResult
from nodesift.store import Store


class MockProber:
    """按 verdict 表返回 ProbeReport 的假探针，不起子进程不联网。"""

    def __init__(self, verdicts: dict[str, str] | None = None):
        # name -> 'stable' | 'flaky' | 'dead'
        self.verdicts = verdicts or {}
        self.probed_names: list[list[str]] = []  # 每次 probe 收到的节点名
        self.self_check_passed = True

    def probe(self, nodes, attempts=3, concurrency=20, on_progress=None) -> ProbeReport:
        names = [str(n["name"]) for n in nodes]
        self.probed_names.append(names)
        results = []
        for name in names:
            verdict = self.verdicts.get(name, "stable")
            if verdict == "stable":
                attempts_list, latency = [True, True, True], 120
            elif verdict == "flaky":
                attempts_list, latency = [True, True, False], 200
            else:
                attempts_list, latency = [False, False, False], None
            results.append(
                ProbeResult(
                    name=name, verdict=verdict, latency_ms=latency, attempts=attempts_list
                )
            )
        return ProbeReport(results=results, self_check_passed=self.self_check_passed)


def make_node(name: str = "node-1", server: str = "hk.example.com") -> Node:
    return Node(
        name=name,
        protocol="vless",
        server=server,
        port=443,
        username=None,
        password="pw-1",
        extra={},
        fingerprint=fingerprint_of(server, 443, "vless", None, "pw-1"),
        sources=["sub_a"],
    )


@pytest.fixture()
def store() -> Store:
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


def seed(store: Store, *names: str) -> dict[str, Node]:
    nodes = {n: make_node(name=n, server=f"{n}.example.com") for n in names}
    for node in nodes.values():
        store.upsert(node)
    return nodes


# -- is_overdue ----------------------------------------------------------------


def test_is_overdue_never_checked(store: Store):
    """从未体检 -> overdue。"""
    assert store.get_last_checkup() is None
    assert is_overdue(store) is True


def test_is_overdue_recent_checkup(store: Store):
    """刚体检过 -> 不 overdue。"""
    store.set_last_checkup(time.time())
    assert is_overdue(store) is False


def test_is_overdue_stale_checkup(store: Store):
    """上次体检在 7 小时前（默认 6h 阈值）-> overdue。"""
    store.set_last_checkup(time.time() - 7 * 3600)
    assert is_overdue(store) is True


def test_is_overdue_custom_hours(store: Store):
    """自定义阈值：2 小时前体检，hours=1 overdue，hours=3 不 overdue。"""
    ts = time.time() - 2 * 3600
    store.set_last_checkup(ts)
    assert is_overdue(store, hours=1.0) is True
    assert is_overdue(store, hours=3.0) is False


# -- 健康度更新 ---------------------------------------------------------------


def test_run_checkup_success_updates_health(store: Store):
    """stable/flaky 记 success：fail_streak 清零、latency 写入。"""
    nodes = seed(store, "good", "shaky")
    store.record_failure(nodes["good"].fingerprint)
    store.record_failure(nodes["shaky"].fingerprint)

    report = run_checkup(store, MockProber({"good": "stable", "shaky": "flaky"}))
    assert isinstance(report, CheckupReport)
    assert report.probed == 2
    assert report.alive == 1
    assert report.flaky == 1
    assert report.dead == 0
    assert report.removed == []
    assert report.self_check_passed is True

    good = store.get(nodes["good"].fingerprint)
    shaky = store.get(nodes["shaky"].fingerprint)
    assert good is not None and good.fail_streak == 0
    assert good.avg_latency_ms == 120
    assert good.last_alive is not None
    assert shaky is not None and shaky.fail_streak == 0
    assert shaky.avg_latency_ms == 200


def test_run_checkup_dead_once_still_in_store(store: Store):
    """第 1 次 dead：fail_streak=1，节点仍在库，不移除。"""
    nodes = seed(store, "deadish")
    report = run_checkup(store, MockProber({"deadish": "dead"}))
    assert report.dead == 1
    assert report.removed == []
    node = store.get(nodes["deadish"].fingerprint)
    assert node is not None
    assert node.fail_streak == 1
    assert store.get_last_checkup() is not None


def test_run_checkup_two_consecutive_dead_removes(store: Store):
    """连续 2 次体检 dead -> 移除，removed_history 有记录。"""
    nodes = seed(store, "gone", "keep")
    prober = MockProber({"gone": "dead", "keep": "stable"})

    run_checkup(store, prober)  # 第 1 次：gone fail_streak=1，保留
    assert store.get(nodes["gone"].fingerprint) is not None

    report = run_checkup(store, prober)  # 第 2 次：gone fail_streak=2，移除
    assert report.removed == ["gone"]
    assert store.get(nodes["gone"].fingerprint) is None
    assert store.get(nodes["keep"].fingerprint) is not None

    history = store.removed_history()
    assert len(history) == 1
    entry = history[0]
    assert entry["name"] == "gone"
    assert entry["fail_count"] == 2
    reason = entry["reason"]
    assert reason["consecutive_fails"] == 2
    assert "last_checkup" in reason


def test_run_checkup_recovery_resets_streak(store: Store):
    """失败一次后成功，streak 清零，再失败一次不移除。"""
    nodes = seed(store, "yo-yo")
    run_checkup(store, MockProber({"yo-yo": "dead"}))
    run_checkup(store, MockProber({"yo-yo": "stable"}))
    run_checkup(store, MockProber({"yo-yo": "dead"}))
    node = store.get(nodes["yo-yo"].fingerprint)
    assert node is not None
    assert node.fail_streak == 1


def test_run_checkup_passes_proxies_to_prober(store: Store):
    """prober 收到的是全库节点转成的 proxy dict。"""
    seed(store, "a", "b")
    prober = MockProber()
    run_checkup(store, prober)
    assert len(prober.probed_names) == 1
    assert sorted(prober.probed_names[0]) == ["a", "b"]


def test_run_checkup_self_check_flag(store: Store):
    """self_check_passed 透传到报告。"""
    seed(store, "a")
    prober = MockProber()
    prober.self_check_passed = False
    report = run_checkup(store, prober)
    assert report.self_check_passed is False


def test_run_checkup_empty_store(store: Store):
    """空库也能跑：prober 不被调用，last_checkup 仍更新。"""
    prober = MockProber()
    report = run_checkup(store, prober)
    assert report.probed == 0
    assert prober.probed_names == []
    assert report.removed == []
    assert store.get_last_checkup() is not None


def test_run_checkup_updates_last_checkup(store: Store):
    """体检后 last_checkup 写为当前时间附近。"""
    seed(store, "a")
    before = time.time()
    run_checkup(store, MockProber())
    assert store.get_last_checkup() >= before
