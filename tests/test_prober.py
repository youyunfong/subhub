"""prober.py 测试：配置生成纯函数单测（快） + mihomo 真实探测集成（slow）。

slow 测试依赖真实网络与本机 Clash Verge 的 profile 文件；
必死对照节点 192.0.2.1:8888 必须 3 次全死，否则 self_check_passed=False。
"""

import os
import subprocess

import pytest
import yaml

from nodesift.prober import (
    CONTROL_NAME,
    Prober,
    ProbeReport,
    build_probe_config,
    find_free_ports,
)

_PROFILE_PATH = (
    r"C:\Users\lenovo\AppData\Roaming\io.github.clash-verge-rev"
    r".clash-verge-rev\profiles\L5y15IHNAGlA.yaml"
)

_DEAD_CONTROL_NODE = {
    "name": "test-control",
    "type": "http",
    "server": "192.0.2.1",
    "port": 8888,
}


def _profile_nodes(count: int = 3) -> list[dict]:
    """从本机 Clash Verge profile 读前 count 个节点（mihomo proxies 同构）。"""
    with open(_PROFILE_PATH, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data["proxies"][0:count]


# ---------------------------------------------------------------------------
# 快速单测：配置生成（不 slow，不起进程）
# ---------------------------------------------------------------------------


def test_build_probe_config_selects_probe_group():
    """GLOBAL 路由项：PROBE select 组含全部业务节点与对照节点名。"""
    nodes = [
        {"name": "a|🇳🇱", "type": "http", "server": "1.2.3.4", "port": 8080},
        {"name": "n2", "type": "http", "server": "5.6.7.8", "port": 8080},
    ]
    cfg = build_probe_config(nodes, mixed_port=17890, controller_port=17891)

    assert cfg["mode"] == "global"
    assert cfg["mixed-port"] == 17890
    assert cfg["external-controller"] == "127.0.0.1:17891"

    groups = {g["name"]: g for g in cfg["proxy-groups"]}
    assert "PROBE" in groups
    assert groups["PROBE"]["type"] == "select"
    # PROBE 组覆盖全部业务节点 + 对照节点，供 PUT /proxies/GLOBAL 指向
    assert set(groups["PROBE"]["proxies"]) == {"a|🇳🇱", "n2", CONTROL_NAME}


def test_build_probe_config_contains_dead_control():
    """对照节点必在 proxies 里且指向 TEST-NET-1 保留地址。"""
    nodes = [{"name": "n1", "type": "http", "server": "1.2.3.4", "port": 8080}]
    cfg = build_probe_config(nodes, mixed_port=17890, controller_port=17891)

    control = next(p for p in cfg["proxies"] if p["name"] == CONTROL_NAME)
    assert control["server"] == "192.0.2.1"
    assert control["port"] == 8888
    # 业务节点原样保留，且不被修改
    assert cfg["proxies"][0]["name"] == "n1"


def test_build_probe_config_yaml_roundtrip_emoji_and_pipe():
    """emoji/竖线节点名经 yaml dump-load 往返无损（配置能被 mihomo 读回）。"""
    nodes = [
        {"name": ">🇳🇱NL|Ls|1128|TG@FProxies| 10", "type": "http",
         "server": "1.2.3.4", "port": 10404, "tls": False, "udp": True},
    ]
    cfg = build_probe_config(nodes, mixed_port=17890, controller_port=17891)
    text = yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False)
    back = yaml.safe_load(text)

    assert back == cfg
    assert back["proxies"][0]["name"] == ">🇳🇱NL|Ls|1128|TG@FProxies| 10"


def test_build_probe_config_rejects_control_name_collision():
    """业务节点与对照节点重名时直接拒绝，避免对照组被顶替。"""
    nodes = [{"name": CONTROL_NAME, "type": "http", "server": "1.2.3.4", "port": 8080}]
    with pytest.raises(ValueError):
        build_probe_config(nodes, mixed_port=17890, controller_port=17891)


def test_find_free_ports_in_dedicated_range():
    """端口段 17890-17989：找到的端口都在段内且互不重复。"""
    ports = find_free_ports(2)
    assert len(ports) == 2
    assert len(set(ports)) == 2
    for p in ports:
        assert 17890 <= p < 17990


# ---------------------------------------------------------------------------
# slow 集成：真实 mihomo 子进程 + 真实网络
# ---------------------------------------------------------------------------


@pytest.fixture()
def prober():
    """使用真实 bin/mihomo.exe 与临时 work_dir 的 Prober。"""
    return Prober(bin_path="bin/mihomo.exe")


@pytest.mark.slow
def test_probe_real_nodes_with_dead_control(prober):
    """3 个真实节点 + 必死对照：对照全死、活节点 attempts 长度 3。

    同时校验进度回调与无 mihomo 残留进程（结束时 poll() 非 None）。
    """
    nodes = _profile_nodes(3) + [_DEAD_CONTROL_NODE]
    progress_calls: list[tuple[int, int, str]] = []

    report = prober.probe(
        nodes,
        attempts=3,
        concurrency=20,
        on_progress=lambda done, total, name: progress_calls.append((done, total, name)),
    )

    assert isinstance(report, ProbeReport)
    # 对照节点（调用方自带的 192.0.2.1 死节点）必须全死且自检通过
    by_name = {r.name: r for r in report.results}
    assert by_name["test-control"].verdict == "dead"
    assert by_name["test-control"].attempts == [False, False, False]
    assert report.self_check_passed is True

    # 3 个业务活节点：attempts 各 3 次，verdict 合法
    for node in _profile_nodes(3):
        result = by_name[node["name"]]
        assert len(result.attempts) == 3
        assert result.verdict in ("stable", "flaky", "dead")
        # 有成功尝试才有延迟值
        if any(result.attempts):
            assert result.latency_ms is not None
        else:
            assert result.latency_ms is None

    # 进度回调：每个业务节点一次（含调用方自带的 test-control），done 递增
    assert len(progress_calls) == 4
    dones = [c[0] for c in progress_calls]
    assert dones == sorted(dones)
    assert all(total == 4 for _, total, _ in progress_calls)

    # 报告带日志路径供排障（临时目录已清，路径字段仍保留）
    assert report.log_path


@pytest.mark.slow
def test_probe_spawns_no_leftover_mihomo():
    """probe 结束后无 mihomo 残留进程：Popen 已退出（poll() 非 None）。"""
    nodes = _profile_nodes(1)
    spawned: list[subprocess.Popen] = []
    original_popen = subprocess.Popen

    def spying_popen(*args, **kwargs):
        proc = original_popen(*args, **kwargs)
        spawned.append(proc)
        return proc

    subprocess.Popen = spying_popen
    try:
        report = Prober(bin_path="bin/mihomo.exe").probe(nodes, attempts=1, concurrency=1)
    finally:
        subprocess.Popen = original_popen

    # 至少起过一个 mihomo 进程，且全部已退出
    assert spawned, "probe 应该至少起过一个 mihomo 子进程"
    for proc in spawned:
        assert proc.poll() is not None
    # 探针本身跑通：对照数据在场
    assert any(r.name == CONTROL_NAME for r in report.results)
