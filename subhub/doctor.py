"""体检器：全库节点跑 prober，按 verdict 更新健康度，连续 2 次失败才移除。

移除不在逐节点阶段做，而是在 run_checkup 末尾统一扫 fail_streak>=2
的节点（"连续 2 次体检失败才移除"），1 次失败的只记数不移除。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from .merger import node_to_mihomo_proxy
from .prober import Prober, ProbeReport

if TYPE_CHECKING:
    from .store import Store

# 连续失败达到该次数才移除
REMOVE_FAIL_STREAK = 2

# ProbeReport 的 on_progress 回调签名
OnProgress = Callable[[int, int, str], None]


def is_overdue(store: Store, hours: float = 6.0) -> bool:
    """距上次体检超过 hours 小时（或从未体检）返回 True。"""
    last = store.get_last_checkup()
    if last is None:
        return True
    return (time.time() - float(last)) > hours * 3600.0


@dataclass
class CheckupReport:
    """一次 run_checkup 的汇总结果。"""

    probed: int
    alive: int  # stable 数
    flaky: int
    dead: int
    removed: list[str]  # 本轮移除的节点名
    self_check_passed: bool


def run_checkup(
    store: Store,
    prober: Prober,
    on_progress: OnProgress | None = None,
) -> CheckupReport:
    """全库体检：store.all() 转 mihomo proxy，探测，更新健康度。

    - stable/flaky → record_success(name 对应 fingerprint, latency_ms)；
    - dead → record_failure；
    - 末尾统一处理移除：fail_streak>=2 的 store.remove，其余不动；
    - 完成后 set_last_checkup(now)。
    """
    nodes = store.all()
    now = time.time()

    report = CheckupReport(
        probed=0, alive=0, flaky=0, dead=0, removed=[], self_check_passed=False
    )
    if nodes:
        proxies = [node_to_mihomo_proxy(n) for n in nodes]
        probe_report: ProbeReport = prober.probe(proxies, on_progress=on_progress)
        report.self_check_passed = probe_report.self_check_passed

        by_name = {n.name: n for n in nodes}
        for result in probe_report.results:
            node = by_name.get(result.name)
            if node is None:
                continue
            report.probed += 1
            if result.verdict == "stable":
                report.alive += 1
                store.record_success(node.fingerprint, result.latency_ms or 0)
            elif result.verdict == "flaky":
                report.flaky += 1
                store.record_success(node.fingerprint, result.latency_ms or 0)
            else:  # dead
                report.dead += 1
                store.record_failure(node.fingerprint)

        # 统一移除：连续 REMOVE_FAIL_STREAK 次失败的节点出库，其余只记数
        for node in store.all():
            if node.fail_streak >= REMOVE_FAIL_STREAK:
                store.remove(
                    node.fingerprint,
                    reason={
                        "last_checkup": now,
                        "consecutive_fails": node.fail_streak,
                    },
                )
                report.removed.append(node.name)

    store.set_last_checkup(now)
    return report
