"""test_api.py：FastAPI 服务端点测试（不起真 mihomo、不碰真网络）。

- probe/checkup 端点：lifespan 启动后把 app.state.prober 换成 FakeProber；
- ASGITransport 不跑 lifespan，fixture 手动进 app.router.lifespan_context；
- 启动自动补跑体检会与断言竞态，fixture 里 monkeypatch app 模块的
  _startup_checkup_runner 为 no-op（不动 doctor.is_overdue，/api/health
  仍用真实现断言 overdue）；
- WS 测试难在 AsyncClient 上做（httpx 不支持 WS）：单独建 app 用 starlette
  TestClient（自带 portal，可同步驱动 websocket_connect）。

anyio 4 自带 pytest 插件（anyio_backend fixture），无需 pytest-asyncio。
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest
import yaml
from httpx import ASGITransport, AsyncClient
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import nodesift.app as app_module
from nodesift import savedialog
from nodesift.app import create_app
from nodesift.prober import ProbeReport, ProbeResult

# -- FakeProber ----------------------------------------------------------------


class FakeProber:
    """假探针：返回构造好的 ProbeReport，sleep 0.1s 模拟进度回调。"""

    def __init__(self, verdict: str = "stable"):
        self.verdict = verdict
        self.probed_count: list[int] = []  # 每次 probe 收到的节点数

    def probe(self, nodes, attempts=3, concurrency=20, on_progress=None):
        self.probed_count.append(len(nodes))
        total = len(nodes)
        results = []
        for i, n in enumerate(nodes):
            name = str(n.get("name", ""))
            time.sleep(0.1)  # 模拟逐节点耗时，给轮询留窗口
            if on_progress is not None:
                on_progress(i + 1, total, name)
            results.append(
                ProbeResult(
                    name=name,
                    verdict=self.verdict,
                    latency_ms=120,
                    attempts=[True, True, True],
                )
            )
        return ProbeReport(results=results, self_check_passed=True)


# -- 工具与 fixture --------------------------------------------------------------


@pytest.fixture()
def anyio_backend() -> str:
    return "asyncio"


def _proxy(name: str, server: str, port: int = 443, type_: str = "vless") -> dict:
    """构造一个测试用 mihomo proxy dict。"""
    return {
        "name": name,
        "type": type_,
        "server": server,
        "port": port,
        "uuid": f"uuid-{name}",
        "tls": True,
    }


def _disable_startup_checkup(monkeypatch) -> None:
    """把启动自动补跑体检压成 no-op。

    不动 doctor.is_overdue 本身（/api/health 要用真实现断言 overdue），
    只让 lifespan 起的补跑线程立刻返回，避免与断言竞态。
    """
    monkeypatch.setattr(app_module, "_startup_checkup_runner", lambda *a, **k: None)


@pytest.fixture()
async def client(tmp_path: Path, monkeypatch):
    """手动跑 lifespan 的 AsyncClient；Prober 换成 FakeProber。

    ASGITransport 不发 lifespan 消息，这里直接进 app.router.lifespan_context。
    """
    _disable_startup_checkup(monkeypatch)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    app = create_app(data_dir=str(data_dir), bin_path="bin/mihomo.exe")

    async with app.router.lifespan_context(app):
        app.state.prober = FakeProber()  # 换掉真 Prober，probe/checkup 不起 mihomo
        transport = ASGITransport(app=app)
        async with AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as http:
            yield http


@pytest.fixture()
def ws_client(tmp_path: Path, monkeypatch):
    """WS 专用：独立 app + 同步 TestClient（portal 驱动，支持 websocket_connect）。"""
    _disable_startup_checkup(monkeypatch)
    data_dir = tmp_path / "ws-data"
    data_dir.mkdir()
    app = create_app(data_dir=str(data_dir), bin_path="bin/mihomo.exe")
    with TestClient(app) as tc:
        app.state.prober = FakeProber()
        yield tc


async def _poll_until_done(client: AsyncClient, task_id: str, timeout: float = 10.0):
    """轮询 GET /api/probe/{task_id} 直到终态，返回最终状态 dict。"""
    deadline = time.monotonic() + timeout
    data = None
    while time.monotonic() < deadline:
        poll = await client.get(f"/api/probe/{task_id}")
        assert poll.status_code == 200
        data = poll.json()
        if data["status"] in ("done", "failed"):
            return data
        await asyncio.sleep(0.05)
    pytest.fail(f"任务 {timeout}s 内未到终态：{data}")


# -- parse ----------------------------------------------------------------------


@pytest.mark.anyio
async def test_parse_vless_uri(client: AsyncClient):
    """vless URI -> kind=node-uri、node_count=1、预览只有 4 个安全字段。"""
    uri = (
        "vless://11111111-2222-3333-4444-555555555555@hk.example.com:443"
        "?security=reality&pbk=PUBKEY&sid=SID#HK-01"
    )
    resp = await client.post("/api/parse", json={"text": uri})
    assert resp.status_code == 200
    data = resp.json()
    assert data["kind"] == "node-uri"
    assert data["node_count"] == 1
    assert len(data["nodes_preview"]) == 1
    preview = data["nodes_preview"][0]
    assert set(preview) == {"name", "type", "server", "port"}
    assert preview["server"] == "hk.example.com"
    assert preview["port"] == 443
    assert preview["type"] == "vless"


@pytest.mark.anyio
async def test_parse_empty_is_unknown_not_500(client: AsyncClient):
    """空输入 / 缺 text 字段 -> unknown，绝不 500。"""
    resp = await client.post("/api/parse", json={"text": ""})
    assert resp.status_code == 200
    data = resp.json()
    assert data["kind"] == "unknown"
    assert data["node_count"] == 0
    assert data["nodes_preview"] == []

    resp2 = await client.post("/api/parse", json={})
    assert resp2.status_code == 200
    assert resp2.json()["kind"] == "unknown"


# -- merge / merge/apply ---------------------------------------------------------


@pytest.mark.anyio
async def test_merge_preview_then_apply(client: AsyncClient):
    """两个同指纹节点：预览 added=1/skipped=1 且不写库；apply 后库 1 个 + 备份存在。"""
    n1 = _proxy("node-a", "a.example.com")
    n2 = dict(n1)  # 同 server/port/type/凭据 -> 同指纹，但换名便于追踪 skipped
    n2["name"] = "node-a-dup"
    nodes = [n1, n2]

    resp = await client.post("/api/merge", json={"nodes": nodes, "source": "manual"})
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["added_names"]) == 1
    assert len(data["skipped_names"]) == 1
    # 预览不写库
    assert (await client.get("/api/nodes")).json()["count"] == 0

    resp = await client.post(
        "/api/merge/apply", json={"nodes": nodes, "source": "manual"}
    )
    assert resp.status_code == 200
    applied = resp.json()
    assert applied["added"] == 1
    assert applied["skipped"] == 1
    backup = Path(applied["backup_path"])
    assert backup.is_file()

    payload = (await client.get("/api/nodes")).json()
    assert payload["count"] == 1
    # /api/nodes 凭据脱敏：直接省略 username/password
    node = payload["nodes"][0]
    assert "username" not in node
    assert "password" not in node
    assert node["name"] == "node-a"


@pytest.mark.anyio
async def test_merge_apply_overwrite_existing_preserves_health(client: AsyncClient):
    """overwrite=true：同指纹覆盖 name/extra，保留健康状态，sources 合并。"""
    old = _proxy("old-name", "ow.example.com")
    resp = await client.post(
        "/api/merge/apply", json={"nodes": [old], "source": "sub_a"}
    )
    assert resp.status_code == 200
    task_id = (await client.post("/api/checkup")).json()["task_id"]
    assert (await _poll_until_done(client, task_id))["status"] == "done"
    before = (await client.get("/api/nodes")).json()["nodes"][0]
    assert before["avg_latency_ms"] == 120
    assert before["last_alive"] is not None

    incoming = _proxy("new-name", "ow.example.com")
    incoming["tls"] = True
    incoming["sni"] = "new.example.com"
    resp = await client.post(
        "/api/merge", json={"nodes": [incoming], "source": "sub_b", "overwrite": True}
    )
    assert resp.status_code == 200
    preview = resp.json()
    assert preview["overwritten_names"] == ["new-name"]
    assert preview["skipped_names"] == []

    resp = await client.post(
        "/api/merge/apply",
        json={"nodes": [incoming], "source": "sub_b", "overwrite": True},
    )
    assert resp.status_code == 200
    applied = resp.json()
    assert applied["added"] == 0
    assert applied["overwritten"] == 1
    assert applied["skipped"] == 0

    nodes = (await client.get("/api/nodes")).json()["nodes"]
    assert len(nodes) == 1
    node = nodes[0]
    assert node["name"] == "new-name"
    assert node["avg_latency_ms"] == 120
    assert node["last_alive"] == before["last_alive"]
    assert node["fail_streak"] == 0
    assert node["sources"] == ["sub_a", "sub_b"]


@pytest.mark.anyio
async def test_merge_bad_payload_is_400(client: AsyncClient):
    """nodes 不是 dict 列表 / source 缺失 -> 400 {"detail": ...} 不裸抛。"""
    resp = await client.post("/api/merge", json={"nodes": "nope", "source": "s"})
    assert resp.status_code == 400
    assert "detail" in resp.json()

    resp2 = await client.post(
        "/api/merge", json={"nodes": [_proxy("x", "x.example.com")]}
    )
    assert resp2.status_code == 400
    assert "detail" in resp2.json()


# -- probe（FakeProber）----------------------------------------------------------


@pytest.mark.anyio
async def test_probe_task_flow(client: AsyncClient):
    """POST /probe -> 轮询到 done，report 含逐节点 verdict 与 self_check。"""
    nodes = [_proxy("p-1", "p1.example.com"), _proxy("p-2", "p2.example.com")]
    resp = await client.post("/api/probe", json={"nodes": nodes})
    assert resp.status_code == 200
    task_id = resp.json()["task_id"]

    data = await _poll_until_done(client, task_id)
    assert data["status"] == "done", data
    assert data["kind"] == "probe"
    report = data["report"]
    assert report["self_check_passed"] is True
    verdicts = {r["name"]: r["verdict"] for r in report["results"]}
    assert verdicts == {"p-1": "stable", "p-2": "stable"}
    assert data["progress"]["total"] == 2
    assert data["progress"]["done"] == 2
    assert data["error"] is None


@pytest.mark.anyio
async def test_probe_task_404(client: AsyncClient):
    """未知 task_id -> 404 {"detail": ...}。"""
    resp = await client.get("/api/probe/does-not-exist")
    assert resp.status_code == 404
    assert "detail" in resp.json()


@pytest.mark.anyio
async def test_probe_empty_nodes_400(client: AsyncClient):
    """空节点列表 -> 400 不起任务。"""
    resp = await client.post("/api/probe", json={"nodes": []})
    assert resp.status_code == 400
    assert "detail" in resp.json()


# -- probe-text / merge-text（凭据不出服务端的 text 直达链路）-----------------------


def _vless_uri(name: str, server: str) -> str:
    """构造一个可被 detect 识别的 vless URI。"""
    return (
        f"vless://11111111-2222-3333-4444-555555555555@{server}:443"
        f"?security=reality&pbk=PUBKEY&sid=SID#{name}"
    )


@pytest.mark.anyio
async def test_probe_text_then_merge_text_full_flow(client: AsyncClient):
    """probe-text(text) -> done -> merge-text 入库：凭据全链路不出服务端。"""
    import nodesift.api as api_module

    text = "\n".join(
        [_vless_uri("t-1", "t1.example.com"), _vless_uri("t-2", "t2.example.com")]
    )
    resp = await client.post(
        "/api/probe-text", json={"text": text, "source": "manual"}
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["kind"] == "node-uri"
    assert data["node_count"] == 2
    assert sorted(data["added_names"]) == ["t-1", "t-2"]
    assert data["skipped_names"] == []
    task_id = data["task_id"]

    # stash 里应有两个完整节点（uuid 凭据在服务端内存）
    assert len(api_module._TEXT_STASH[task_id]) == 2

    done = await _poll_until_done(client, task_id)
    assert done["status"] == "done", done
    assert done["report"]["self_check_passed"] is True

    # merge-text 前库是空的
    assert (await client.get("/api/nodes")).json()["count"] == 0
    resp = await client.post(
        "/api/merge-text",
        json={"task_id": task_id, "source": "manual", "only_alive": True},
    )
    assert resp.status_code == 200, resp.text
    applied = resp.json()
    assert applied["added"] == 2
    assert applied["skipped"] == 0
    backup = Path(applied["backup_path"])
    assert backup.is_file()

    payload = (await client.get("/api/nodes")).json()
    assert payload["count"] == 2
    # 测活得出的延迟应已回写进库（导出排序依赖此值）
    latencies = {n["name"]: n["avg_latency_ms"] for n in payload["nodes"]}
    assert all(v is not None and v > 0 for v in latencies.values()), latencies
    # 入库后 stash 清空，重复 merge-text -> 404
    resp2 = await client.post(
        "/api/merge-text", json={"task_id": task_id, "source": "manual"}
    )
    assert resp2.status_code == 404


@pytest.mark.anyio
async def test_probe_text_merge_text_dry_run_and_dup(client: AsyncClient):
    """dry_run 不写库；重复节点 apply 时 skipped=2、backup_path=null。"""
    text = "\n".join(
        [_vless_uri("d-1", "d1.example.com"), _vless_uri("d-2", "d2.example.com")]
    )
    resp = await client.post(
        "/api/probe-text", json={"text": text, "source": "manual"}
    )
    assert resp.status_code == 200
    task_id = resp.json()["task_id"]
    await _poll_until_done(client, task_id)

    resp = await client.post(
        "/api/merge-text",
        json={"task_id": task_id, "source": "manual", "dry_run": True},
    )
    assert resp.status_code == 200
    assert resp.json()["added"] == 2
    assert (await client.get("/api/nodes")).json()["count"] == 0

    # 真正入库
    resp = await client.post(
        "/api/merge-text", json={"task_id": task_id, "source": "manual"}
    )
    assert resp.status_code == 200
    assert resp.json()["added"] == 2

    # 再次 probe-text 相同文本：预览全部 skipped；merge-text 全跳过、无备份
    resp = await client.post(
        "/api/probe-text", json={"text": text, "source": "manual"}
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["added_names"] == []
    assert sorted(data["skipped_names"]) == ["d-1", "d-2"]
    task_id2 = data["task_id"]
    await _poll_until_done(client, task_id2)

    resp = await client.post(
        "/api/merge-text", json={"task_id": task_id2, "source": "manual"}
    )
    assert resp.status_code == 200
    applied = resp.json()
    assert applied["added"] == 0
    assert applied["skipped"] == 2
    assert applied["backup_path"] is None


@pytest.mark.anyio
async def test_probe_text_bad_input_400(client: AsyncClient):
    """空 text / 不可识别文本 / 缺 source -> 400 {"detail": ...} 不起任务。"""
    resp = await client.post("/api/probe-text", json={"text": "", "source": "s"})
    assert resp.status_code == 400
    assert "detail" in resp.json()

    resp = await client.post(
        "/api/probe-text", json={"text": "hello not a sub", "source": "s"}
    )
    assert resp.status_code == 400
    assert "detail" in resp.json()

    resp = await client.post(
        "/api/probe-text", json={"text": _vless_uri("x", "x.example.com")}
    )
    assert resp.status_code == 400


@pytest.mark.anyio
async def test_merge_text_before_done_or_unknown_400_404(client: AsyncClient):
    """任务未 done -> 400；未知 task_id -> 404。"""
    text = _vless_uri("w-1", "w1.example.com")
    resp = await client.post(
        "/api/probe-text", json={"text": text, "source": "manual"}
    )
    assert resp.status_code == 200
    task_id = resp.json()["task_id"]

    # 任务还在跑（FakeProber 每节点 sleep 0.1s）就请求入库 -> 400
    resp = await client.post(
        "/api/merge-text", json={"task_id": task_id, "source": "manual"}
    )
    assert resp.status_code == 400
    assert "detail" in resp.json()

    # 未知 task_id -> 404
    resp = await client.post(
        "/api/merge-text", json={"task_id": "nope", "source": "manual"}
    )
    assert resp.status_code == 404


@pytest.mark.anyio
async def test_merge_text_overwrite_alive_and_default_skip(client: AsyncClient):
    """merge-text overwrite：存活重复节点被覆盖；不传 overwrite 仍默认跳过。"""
    text1 = _vless_uri("ov-1", "ov1.example.com")
    resp = await client.post(
        "/api/probe-text", json={"text": text1, "source": "manual"}
    )
    assert resp.status_code == 200
    task_id = resp.json()["task_id"]
    await _poll_until_done(client, task_id)
    resp = await client.post(
        "/api/merge-text",
        json={"task_id": task_id, "source": "manual", "only_alive": True},
    )
    assert resp.status_code == 200
    assert resp.json()["added"] == 1
    assert resp.json()["overwritten"] == 0

    # 同指纹（同 server/port/type/uuid）换名重测：overwrite=true 应覆盖
    text2 = _vless_uri("ov-1-new", "ov1.example.com")
    resp = await client.post(
        "/api/probe-text", json={"text": text2, "source": "manual"}
    )
    task_id2 = resp.json()["task_id"]
    await _poll_until_done(client, task_id2)
    resp = await client.post(
        "/api/merge-text",
        json={
            "task_id": task_id2,
            "source": "manual",
            "only_alive": True,
            "overwrite": True,
        },
    )
    assert resp.status_code == 200
    applied = resp.json()
    assert applied["added"] == 0
    assert applied["overwritten"] == 1
    assert applied["skipped"] == 0
    assert applied["backup_path"] is not None
    nodes = (await client.get("/api/nodes")).json()["nodes"]
    assert len(nodes) == 1
    assert nodes[0]["name"] == "ov-1-new"

    # 再来一次同指纹、不传 overwrite：默认跳过、不写库
    text3 = _vless_uri("ov-1-skip", "ov1.example.com")
    resp = await client.post(
        "/api/probe-text", json={"text": text3, "source": "manual"}
    )
    task_id3 = resp.json()["task_id"]
    await _poll_until_done(client, task_id3)
    resp = await client.post(
        "/api/merge-text",
        json={"task_id": task_id3, "source": "manual", "only_alive": True},
    )
    assert resp.status_code == 200
    skipped = resp.json()
    assert skipped["added"] == 0
    assert skipped["overwritten"] == 0
    assert skipped["skipped"] == 1
    assert skipped["backup_path"] is None


# -- checkup（FakeProber 全 stable）-----------------------------------------------


@pytest.mark.anyio
async def test_checkup_updates_health(client: AsyncClient):
    """checkup（FakeProber 全 stable）-> done，health.last_checkup 更新。"""
    nodes = [_proxy("c-1", "c1.example.com"), _proxy("c-2", "c2.example.com")]
    resp = await client.post(
        "/api/merge/apply", json={"nodes": nodes, "source": "manual"}
    )
    assert resp.status_code == 200
    assert (await client.get("/api/health")).json()["node_count"] == 2

    resp = await client.post("/api/checkup")
    assert resp.status_code == 200
    task_id = resp.json()["task_id"]

    data = await _poll_until_done(client, task_id)
    assert data["status"] == "done", data
    assert data["kind"] == "checkup"
    report = data["report"]
    assert report["probed"] == 2
    assert report["alive"] == 2
    assert report["dead"] == 0
    assert report["removed"] == []
    assert report["self_check_passed"] is True

    health = (await client.get("/api/health")).json()
    assert health["node_count"] == 2
    assert health["last_checkup"] is not None
    assert health["overdue"] is False
    assert health["version"] == "0.1.0"


# -- export ----------------------------------------------------------------------


@pytest.mark.anyio
async def test_export_clash(client: AsyncClient):
    """export clash -> output/working-nodes.yaml 存在且 yaml 含节点。"""
    nodes = [_proxy("e-1", "e1.example.com"), _proxy("e-2", "e2.example.com")]
    resp = await client.post(
        "/api/merge/apply", json={"nodes": nodes, "source": "manual"}
    )
    assert resp.status_code == 200

    resp = await client.post("/api/export", json={"format": "clash"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["exported"] == 2
    assert data["skipped"] == 0
    path = Path(data["path"])
    assert path.is_file()
    assert path.name == "working-nodes.yaml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    names = {p["name"] for p in config["proxies"]}
    assert names == {"e-1", "e-2"}


@pytest.mark.anyio
async def test_export_unknown_format_400(client: AsyncClient):
    """未知格式 -> 400 {"detail": ...}。"""
    resp = await client.post("/api/export", json={"format": "nope"})
    assert resp.status_code == 400
    assert "detail" in resp.json()


@pytest.mark.anyio
async def test_export_choose_path_writes_file_and_sets_main_file(
    client: AsyncClient, tmp_path: Path, monkeypatch
):
    """choose_path=true：走系统对话框写用户所选文件，并记为首页主文件。"""
    nodes = [_proxy("s-1", "s1.example.com")]
    resp = await client.post(
        "/api/merge/apply", json={"nodes": nodes, "source": "manual"}
    )
    assert resp.status_code == 200

    target = tmp_path / "exported" / "my-working.yaml"
    target.parent.mkdir()
    seen: dict = {}

    def fake_dialog(**kwargs):
        seen.update(kwargs)
        return str(target)

    monkeypatch.setattr(savedialog, "ask_save_path", fake_dialog)

    resp = await client.post(
        "/api/export", json={"format": "clash", "choose_path": True}
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "cancelled" not in data
    assert data["path"] == str(target)
    assert data["exported"] == 1
    assert target.is_file()
    assert seen["initial_file"] == "working-nodes.yaml"
    assert seen["initial_dir"] == savedialog.desktop_dir()
    assert seen["defaultextension"] == ".yaml"

    home = (await client.get("/api/home")).json()
    assert home["main_file"]["exists"] is True
    assert home["main_file"]["path"] == str(target)
    assert home["main_file"]["node_count"] == 1


@pytest.mark.anyio
async def test_export_choose_path_cancel(client: AsyncClient, monkeypatch):
    """choose_path=true 用户取消：返回 cancelled，不写文件不改主文件。"""
    nodes = [_proxy("s-2", "s2.example.com")]
    resp = await client.post(
        "/api/merge/apply", json={"nodes": nodes, "source": "manual"}
    )
    assert resp.status_code == 200
    monkeypatch.setattr(savedialog, "ask_save_path", lambda **kwargs: None)

    resp = await client.post(
        "/api/export", json={"format": "clash", "choose_path": True}
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["cancelled"] is True
    assert data["path"] is None

    home = (await client.get("/api/home")).json()
    assert home["main_file"]["exists"] is False


# -- nodes 删除 / removals -------------------------------------------------------


@pytest.mark.anyio
async def test_delete_node_records_removal(client: AsyncClient):
    """DELETE /nodes/{fp} -> removals 有 manual 记录；重复删 404。"""
    nodes = [_proxy("d-1", "d1.example.com")]
    resp = await client.post(
        "/api/merge/apply", json={"nodes": nodes, "source": "manual"}
    )
    assert resp.status_code == 200

    listed = (await client.get("/api/nodes")).json()
    fp = listed["nodes"][0]["fingerprint"]

    resp = await client.delete(f"/api/nodes/{fp}")
    assert resp.status_code == 200
    assert resp.json()["removed"] == fp

    resp2 = await client.delete(f"/api/nodes/{fp}")
    assert resp2.status_code == 404

    removals = (await client.get("/api/removals")).json()["removals"]
    assert len(removals) == 1
    entry = removals[0]
    assert entry["name"] == "d-1"
    assert entry["fingerprint"] == fp
    assert "manual" in entry["reason"]

    assert (await client.get("/api/nodes")).json()["count"] == 0


# -- health 基线 ------------------------------------------------------------------


@pytest.mark.anyio
async def test_health_fresh_store(client: AsyncClient):
    """空库：node_count=0、overdue=True、last_checkup=None、version 固定。"""
    health = (await client.get("/api/health")).json()
    assert health["node_count"] == 0
    assert health["overdue"] is True
    assert health["last_checkup"] is None
    assert health["version"] == "0.1.0"


# -- home dashboard ---------------------------------------------------------------


@pytest.mark.anyio
async def test_home_empty_store(client: AsyncClient):
    """空库首页：主文件不存在、节点/地区为空。"""
    resp = await client.get("/api/home")
    assert resp.status_code == 200
    data = resp.json()
    assert data["main_file"]["exists"] is False
    assert data["main_file"]["format"] == "clash"
    assert data["summary"] == {
        "total": 0,
        "valid": 0,
        "suspected_public": 0,
        "avg_latency_ms": None,
        "fastest": None,
        "regions": 0,
    }
    assert data["regions"] == []
    assert data["nodes"] == []


@pytest.mark.anyio
async def test_home_reports_node_file_and_public_flag(client: AsyncClient):
    """入库 + 体检 + 导出后：有效节点/地区/延迟/疑似公共标记与脱敏主文件预览。"""
    nodes = [
        _proxy(">🇳🇱NL|Ls|1128|TG@FProxies| 10", "n1.example.com"),
        _proxy("bucharest-blade4-rack451", "n2.example.com"),
    ]
    resp = await client.post(
        "/api/merge/apply", json={"nodes": nodes, "source": "manual"}
    )
    assert resp.status_code == 200

    task_id = (await client.post("/api/checkup")).json()["task_id"]
    data = await _poll_until_done(client, task_id)
    assert data["status"] == "done"

    resp = await client.post("/api/export", json={"format": "clash"})
    assert resp.status_code == 200

    resp = await client.get("/api/home")
    assert resp.status_code == 200
    home = resp.json()

    main_file = home["main_file"]
    assert main_file["exists"] is True
    assert main_file["format"] == "clash"
    assert main_file["filename"] == "working-nodes.yaml"
    assert main_file["updated_at"] is not None
    assert main_file["node_count"] == 2
    assert "preview" not in main_file

    summary = home["summary"]
    assert summary["total"] == 2
    assert summary["valid"] == 2
    assert summary["suspected_public"] == 1
    assert summary["avg_latency_ms"] == 120
    assert summary["regions"] == 2
    assert summary["fastest"]["latency_ms"] == 120

    flags = {n["name"]: n["suspected_public"] for n in home["nodes"]}
    assert flags[">🇳🇱NL|Ls|1128|TG@FProxies| 10"] is True
    assert flags["bucharest-blade4-rack451"] is False
    regions = {r["region"]: r for r in home["regions"]}
    assert regions["🇳🇱 荷兰"]["valid"] == 1
    assert regions["🇷🇴 罗马尼亚"]["avg_latency_ms"] == 120


# -- WebSocket（增强通道）----------------------------------------------------------


def test_ws_pushes_task_state(ws_client: TestClient):
    """WS 推任务状态 JSON；done 后服务端关闭连接（客户端收到 disconnect）。"""
    resp = ws_client.post(
        "/api/probe", json={"nodes": [_proxy("w-1", "w1.example.com")]}
    )
    assert resp.status_code == 200
    task_id = resp.json()["task_id"]

    # 等任务终态（FakeProber 每节点 sleep 0.1s）
    deadline = time.monotonic() + 10.0
    data = None
    while time.monotonic() < deadline:
        data = ws_client.get(f"/api/probe/{task_id}").json()
        if data["status"] in ("done", "failed"):
            break
        time.sleep(0.05)
    assert data is not None and data["status"] == "done", data

    with ws_client.websocket_connect(f"/api/ws/{task_id}") as ws:
        msg = ws.receive_json()
        assert msg["task_id"] == task_id
        assert msg["status"] == "done"
        assert msg["report"] is not None
        # done 后服务端主动关闭：再收抛 WebSocketDisconnect
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def test_ws_unknown_task_closes(ws_client: TestClient):
    """未知 task 的 WS：收到 error 提示后关闭。"""
    with ws_client.websocket_connect("/api/ws/nope") as ws:
        msg = ws.receive_json()
        assert "error" in msg
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
