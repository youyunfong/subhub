"""探针池：起自带 mihomo 核心子进程，真实测每个节点的可用性。

流程：
1. 在 17890-17989 段找空闲的 mixed-port 与 external-controller 端口；
2. 生成 global 模式探针配置（业务节点 + 必死对照节点 + PROBE select 组）；
3. 子进程起 bin/mihomo.exe，等 external-controller 就绪；
4. PUT /proxies/GLOBAL 切到 PROBE 组（GLOBAL 默认 DIRECT，不切会全绿假阳性）；
5. 逐节点打官方 delay API（天然按节点隔离，不经 GLOBAL 选择），attempts 次取成败；
6. 对照节点必须全死，否则 self_check_passed=False（批次视为无效）。

所有 requests 会话 trust_env=False，绝不走系统代理。
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from urllib.parse import quote

import requests
import yaml

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

CONTROL_NAME = "__SUBLESS_CONTROL__"
"""必死对照节点名：192.0.2.1 是 TEST-NET-1 保留地址，连接必然超时。"""

_CONTROL_PROXY = {
    "name": CONTROL_NAME,
    "type": "http",
    "server": "192.0.2.1",
    "port": 8888,
}

_PROBE_GROUP = "PROBE"
_DELAY_URL = "http://www.gstatic.com/generate_204"
_DELAY_URL_ENCODED = quote(_DELAY_URL, safe="")
_DELAY_TIMEOUT_MS = 5000
_VERSION_TIMEOUT = 2.0
_SELECT_TIMEOUT = 5.0
_DELAY_REQ_TIMEOUT = 12.0  # 覆盖核心侧 5s 探测 + API 开销

_PORT_RANGE = range(17890, 17990)
_CORE_STARTUP_TIMEOUT = 15.0
_LOG_TAIL_CHARS = 500


# ---------------------------------------------------------------------------
# 结果结构
# ---------------------------------------------------------------------------


@dataclass
class ProbeResult:
    """单个节点的探测结果。

    attempts 为每次尝试的成败列表；latency_ms 为成功尝试中的最小延迟，
    全部失败时为 None。
    """

    name: str
    verdict: str  # 'stable' | 'flaky' | 'dead'
    latency_ms: int | None
    attempts: list[bool]


@dataclass
class ProbeReport:
    """probe() 的整体结果。

    self_check_passed=False 时本批结果不可信（对照节点竟然活了，
    或对照数据缺失），调用方应视为无效批次。
    """

    results: list[ProbeResult] = field(default_factory=list)
    self_check_passed: bool = False
    log_path: str | None = None


class ProberError(RuntimeError):
    """探针核心起不来或外部控制接口异常不可用。"""


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------


def build_probe_config(nodes: list[dict], mixed_port: int, controller_port: int) -> dict:
    """生成 mihomo global 模式探针配置（可单测的纯函数）。

    - mode 必须 global；不带 rules（global 模式 MATCH 不需要 GEOIP 库）；
    - 业务节点 + 必死对照节点全量入 proxies；
    - PROBE select 组含全部节点名，供 GLOBAL 路由指向。
    """
    proxies = [dict(n) for n in nodes]
    names = [str(n["name"]) for n in proxies]
    if CONTROL_NAME in names:
        raise ValueError(f"业务节点名与对照节点名冲突：{CONTROL_NAME}")
    proxies.append(dict(_CONTROL_PROXY))
    return {
        "mixed-port": mixed_port,
        "external-controller": f"127.0.0.1:{controller_port}",
        "mode": "global",
        "log-level": "info",
        "proxies": proxies,
        "proxy-groups": [
            {
                "name": _PROBE_GROUP,
                "type": "select",
                "proxies": names + [CONTROL_NAME],
            }
        ],
    }


def find_free_ports(count: int = 2) -> list[int]:
    """在 17890-17989 段内找 count 个空闲 TCP 端口。

    通过对 127.0.0.1 bind 试探；并发竞争窗口极小（bind 与核心真正
    监听之间），失败时调用方可整批换端口重试。
    """
    picked: list[int] = []
    for port in _PORT_RANGE:
        if len(picked) >= count:
            break
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
        picked.append(port)
    if len(picked) < count:
        raise ProberError(f"17890-17989 段空闲端口不足：需要 {count}，只找到 {len(picked)}")
    return picked


def _tail(path: str, chars: int = _LOG_TAIL_CHARS) -> str:
    """读文件末尾 chars 字节，日志文件排障用。"""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - chars))
            return f.read().decode("utf-8", errors="replace")
    except OSError:
        return "(日志不可读)"


# ---------------------------------------------------------------------------
# 会话
# ---------------------------------------------------------------------------


def _api_session() -> requests.Session:
    """external-controller API 会话：trust_env=False，绝不走系统代理。"""
    session = requests.Session()
    session.trust_env = False
    return session


# ---------------------------------------------------------------------------
# Prober
# ---------------------------------------------------------------------------


class Prober:
    """自带 mihomo 核心探针：真实发请求测节点可用性。"""

    def __init__(self, bin_path: str = "bin/mihomo.exe", work_dir: str | None = None):
        self.bin_path = str(bin_path)
        self.work_dir = str(work_dir) if work_dir is not None else None

    # -- 对外入口 ---------------------------------------------------------

    def probe(
        self,
        nodes: list[dict],
        attempts: int = 3,
        concurrency: int = 20,
        on_progress: Callable[[int, int, str], None] | None = None,
    ) -> ProbeReport:
        """探测一批节点，返回逐节点 verdict 的报告。

        - attempts：每节点尝试次数，默认 3；verdict 规则：
          全过 stable，n_pass>=2 flaky，其余 dead；
        - concurrency：delay API 并发线程数；
        - on_progress(done, total, last_name)：每完成一个节点回调一次，
          线程安全（加锁串行化），可 None；
        - 对照节点全死则 self_check_passed=True；对照缺失或竟然活了则
          self_check_passed=False，结果仍返回但批次应视为无效。
        """
        if attempts < 1:
            raise ValueError("attempts 必须 >= 1")
        nodes = [dict(n) for n in nodes]
        if not nodes:
            return ProbeReport(results=[], self_check_passed=False)

        report = ProbeReport()
        own_dir = self.work_dir is None
        work_dir = self.work_dir or tempfile.mkdtemp(prefix="nodesift-probe-")
        work_dir = os.path.abspath(work_dir)
        os.makedirs(work_dir, exist_ok=True)
        config_path = os.path.join(work_dir, "probe-config.yaml")
        log_path = os.path.join(work_dir, "mihomo.log")
        report.log_path = log_path

        mixed_port, controller_port = find_free_ports(2)
        config = build_probe_config(nodes, mixed_port, controller_port)

        proc: subprocess.Popen | None = None
        session = _api_session()
        lock = threading.Lock()
        progress = _Progress(on_progress, lock)
        base = f"http://127.0.0.1:{controller_port}"
        try:
            with open(config_path, "w", encoding="utf-8") as f:
                yaml.safe_dump(config, f, allow_unicode=True, sort_keys=False)

            log_file = open(log_path, "ab")
            try:
                proc = subprocess.Popen(
                    [self.bin_path, "-f", config_path, "-d", work_dir],
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    cwd=work_dir,
                )
            finally:
                log_file.close()

            self._wait_controller_ready(base, log_path)
            self._select_probe_group(session, base, log_path)
            report.results = self._probe_all(
                session, base, nodes, attempts, concurrency, progress
            )
            report.self_check_passed = self._control_passed(report)
        finally:
            self._shutdown(proc)
            if own_dir:
                _cleanup_work_dir(work_dir, keep=[log_path])
        return report

    # -- 生命周期片段 ------------------------------------------------------

    def _wait_controller_ready(self, base: str, log_path: str) -> None:
        """轮询 GET /version 直到核心就绪，最多 15s；失败抛 ProberError。"""
        deadline = time.monotonic() + _CORE_STARTUP_TIMEOUT
        last_error = ""
        while time.monotonic() < deadline:
            try:
                resp = _api_session().get(f"{base}/version", timeout=_VERSION_TIMEOUT)
                if resp.status_code == 200:
                    return
                last_error = f"HTTP {resp.status_code}"
            except requests.RequestException as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            time.sleep(0.3)
        raise ProberError(
            f"mihomo external-controller {_CORE_STARTUP_TIMEOUT:.0f}s 内未就绪"
            f"（最后错误：{last_error}）。日志尾部：\n{_tail(log_path)}"
        )

    def _select_probe_group(self, session: requests.Session, base: str, log_path: str) -> None:
        """PUT /proxies/GLOBAL 选到 PROBE 组。

        GLOBAL 默认 DIRECT，不切的话走 mixed-port 的测法会全部假阳性；
        delay API 虽不经此选择，但保留此步作为探针池语义完整性防线。
        """
        try:
            resp = session.put(
                f"{base}/proxies/GLOBAL",
                json={"name": _PROBE_GROUP},
                timeout=_SELECT_TIMEOUT,
            )
        except requests.RequestException as exc:
            raise ProberError(f"选择 GLOBAL 探针组失败：{exc}") from exc
        if resp.status_code not in (200, 204):
            raise ProberError(
                f"PUT /proxies/GLOBAL 返回 {resp.status_code}：{resp.text[:200]}"
                f"。日志尾部：\n{_tail(log_path)}"
            )

    # -- 逐节点探测 --------------------------------------------------------

    def _probe_all(
        self,
        session: requests.Session,
        base: str,
        nodes: list[dict],
        attempts: int,
        concurrency: int,
        progress: "_Progress",
    ) -> list[ProbeResult]:
        """ThreadPoolExecutor 并发打 delay API，每节点 attempts 次。"""
        total = len(nodes)
        all_names = [str(n["name"]) for n in nodes] + [CONTROL_NAME]

        def probe_one(node: dict) -> ProbeResult:
            name = str(node["name"])
            result = self._probe_name(session, base, name, attempts)
            progress.step(result.name, total)
            return result

        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            results = list(pool.map(probe_one, nodes))
        # 对照节点不在业务并发里，单独补测并保持报告节点顺序
        control = self._probe_name(session, base, CONTROL_NAME, attempts)
        ordered = [r for r in results if r.name != CONTROL_NAME]
        ordered.append(control)
        # 完整性校验：确保没有节点被意外遗漏
        got = {r.name for r in ordered}
        missing = [n for n in all_names if n not in got]
        if missing:
            raise ProberError(f"探测遗漏节点：{missing}")
        return ordered

    def _probe_name(
        self, session: requests.Session, base: str, name: str, attempts: int
    ) -> ProbeResult:
        """对一个节点名打 attempts 次 delay API，汇总成 ProbeResult。"""
        outcomes: list[bool] = []
        latencies: list[int] = []
        for _ in range(attempts):
            ok, latency = self._one_delay_attempt(session, base, name)
            outcomes.append(ok)
            if ok and latency is not None:
                latencies.append(latency)
        return ProbeResult(
            name=name,
            verdict=_verdict(outcomes),
            latency_ms=min(latencies) if latencies else None,
            attempts=outcomes,
        )

    def _one_delay_attempt(
        self, session: requests.Session, base: str, name: str
    ) -> tuple[bool, int | None]:
        """GET /proxies/<name>/delay 一次。

        返回 (ok, latency_ms)。核心侧 timeout=5000ms；请求层再兜一层
        12s 超时。节点名用 quote(name, safe='') 编码（emoji/竖线安全）。
        API 直接按节点名操作，不经 GLOBAL 选择，天然隔离。
        """
        url = (
            f"{base}/proxies/{quote(name, safe='')}/delay"
            f"?url={_DELAY_URL_ENCODED}&timeout={_DELAY_TIMEOUT_MS}"
        )
        try:
            resp = session.get(url, timeout=_DELAY_REQ_TIMEOUT)
        except requests.RequestException:
            return False, None
        if resp.status_code != 200:
            return False, None
        try:
            delay = int(resp.json().get("delay"))
        except (ValueError, TypeError, AttributeError):
            return False, None
        return True, delay

    def _control_passed(self, report: ProbeReport) -> bool:
        """对照节点必须全死。缺失对照或对照有成功尝试即 False。"""
        control = next(
            (r for r in report.results if r.name == CONTROL_NAME), None
        )
        if control is None:
            return False
        return not any(control.attempts)

    # -- 进程收尾 ----------------------------------------------------------

    def _shutdown(self, proc: subprocess.Popen | None) -> None:
        """terminate → wait(3s) → kill，保证无 mihomo 残留进程。"""
        if proc is None:
            return
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
            try:
                proc.wait(timeout=3)
                return
            except subprocess.TimeoutExpired:
                pass
            proc.kill()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
        except OSError:
            pass


class _Progress:
    """线程安全的进度回调封装：None 安全、完成数计数、异常不外溢。"""

    def __init__(self, callback: Callable[[int, int, str], None] | None, lock: threading.Lock):
        self._callback = callback
        self._lock = lock
        self._done = 0

    def step(self, name: str, total: int) -> None:
        if self._callback is None:
            return
        with self._lock:
            self._done += 1
            done = self._done
        try:
            self._callback(done, total, name)
        except Exception:
            pass


def _verdict(outcomes: list[bool]) -> str:
    """全过 stable；n_pass>=2 flaky；其余 dead。attempts 可配但阈值固定。"""
    n_pass = sum(1 for ok in outcomes if ok)
    if n_pass == len(outcomes):
        return "stable"
    if n_pass >= 2:
        return "flaky"
    return "dead"


def _cleanup_work_dir(work_dir: str, keep: list[str] | None = None) -> None:
    """清理临时 work_dir，保留日志文件供排障；失败静默（Windows 文件占用）。"""
    keep_set = {os.path.abspath(p) for p in (keep or [])}
    root = Path(work_dir)
    for path in sorted(root.rglob("*"), reverse=True):
        if os.path.abspath(str(path)) in keep_set:
            continue
        try:
            if path.is_dir():
                path.rmdir()
            else:
                path.unlink()
        except OSError:
            pass
    if os.path.abspath(work_dir) not in keep_set:
        try:
            root.rmdir()
        except OSError:
            pass
