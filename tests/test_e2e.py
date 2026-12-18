"""test_e2e.py：真实端到端集成（slow）。

真实网络 + 真实 bin/mihomo.exe，但小规模（现役 profile 前 5 个节点），
走完整用户链路：粘贴识别 -> 测活 -> 整合入库 -> 导出 clash 配置。

隔离保证：
- 独立临时 data_dir（tmp_path），绝不碰仓库 data/ 真实库；
- fixture monkeypatch nodesift.app 的 is_overdue 恒 False，防止 lifespan
  空库自动补跑体检的后台线程起第二个 mihomo 与主流程抢探针端口；
- mihomo 子进程回收由 Prober.probe 的 finally 保证（terminate -> kill）。

断言原则：允许网络抖动导致部分节点 dead，只验证
self_check_passed、results 长度、merge added 数与测活结果一致，
不断言"必须有活节点"。
"""

from __future__ import annotations

import asyncio
import shutil
import time
from pathlib import Path

import pytest
import yaml
from httpx import ASGITransport, AsyncClient

import nodesift.app as app_module
from nodesift.app import create_app

# 现役 working-nodes.yaml（本机 Clash Verge profile，112 个真实节点）
_PROFILE_PATH = (
    r"C:\Users\lenovo\AppData\Roaming\io.github.clash-verge-rev"
    r".clash-verge-rev\profiles\L5y15IHNAGlA.yaml"
)

_NODE_COUNT = 5
_POLL_TIMEOUT = 120.0  # 秒：真实网络 5 节点 x3 attempts，留足余量


def _profile_proxies(count: int = _NODE_COUNT) -> list[dict]:
    """读现役 profile 前 count 个节点（mihomo proxies 同构 dict）。"""
    with open(_PROFILE_PATH, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return [dict(n) for n in data["proxies"][:count]]


@pytest.fixture()
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture()
def data_dir(tmp_path: Path) -> Path:
    """独立临时数据目录：测试结束整个删掉，绝不污染真实 data/。

    tmp_path 由 pytest 自管；这里再显式 shutil.rmtree 一遍，保证库文件、
    备份、导出产物全部随之清除（Windows 下 sqlite 连接已随 lifespan 关闭，
    不残留占用）。
    """
    path = tmp_path / "e2e-data"
    path.mkdir()
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture()
async def client(data_dir: Path, monkeypatch):
    """手动跑 lifespan 的 AsyncClient，真实 Prober、真实网络。

    monkeypatch nodesift.app 里引用的 doctor.is_overdue 为恒 False：
    空库 get_last_checkup() 返回 None 会让 lifespan 认为体检过期，
    后台线程自动补跑会起第二个真探针，与 e2e 主流程抢 17890 段端口。
    """
    monkeypatch.setattr(app_module.doctor, "is_overdue", lambda store, hours=6.0: False)

    app = create_app(data_dir=str(data_dir), bin_path="bin/mihomo.exe")
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as http:
            yield http


async def _poll_until_done(
    client: AsyncClient, task_id: str, timeout: float = _POLL_TIMEOUT
) -> dict:
    """轮询 GET /api/probe/{task_id} 直到终态，返回最终状态 dict。"""
    deadline = time.monotonic() + timeout
    data = None
    while time.monotonic() < deadline:
        poll = await client.get(f"/api/probe/{task_id}")
        assert poll.status_code == 200
        data = poll.json()
        if data["status"] in ("done", "failed"):
            return data
        await asyncio.sleep(1.0)
    pytest.fail(f"任务 {timeout}s 内未到终态：{data}")


@pytest.mark.slow
@pytest.mark.anyio
async def test_full_flow_probe_merge_export_real_network(
    client: AsyncClient, data_dir: Path
):
    """粘贴 -> 识别 -> 测活 -> 整合入库 -> 导出 clash 的完整真实链路。

    a. probe-text（最小 clash-yaml 片段）-> task_id；
    b. 轮询 done：results 长度 5、self_check_passed True；
    c. merge-text only_alive：added 数与测活存活（stable+flaky）数一致；
    d. /api/nodes 数量匹配；export clash 后读回 yaml 校验
       节点全在、含 🚀 节点选择 / ♻️ 自动选择分组、MATCH 规则、
       emoji/竖线节点名无损。
    """
    proxies = _profile_proxies(_NODE_COUNT)
    names = [str(n["name"]) for n in proxies]
    assert len(names) == len(set(names)), "fixture 前 5 个节点名不应重复"
    text = yaml.safe_dump({"proxies": proxies}, allow_unicode=True, sort_keys=False)

    # -- a. 粘贴文本一步起测活任务 ---------------------------------------
    resp = await client.post(
        "/api/probe-text", json={"text": text, "source": "e2e-test"}
    )
    assert resp.status_code == 200, resp.text
    started = resp.json()
    assert started["kind"] == "clash-yaml"
    assert started["node_count"] == _NODE_COUNT
    assert sorted(started["added_names"]) == sorted(names)
    assert started["skipped_names"] == []
    task_id = started["task_id"]

    # -- b. 轮询至 done -----------------------------------------------------
    final = await _poll_until_done(client, task_id)
    assert final["status"] == "done", final
    report = final["report"]
    assert report["self_check_passed"] is True, (
        "必死对照节点竟然活了，本批结果不可信"
    )
    results = report["results"]
    # 业务 5 节点 + 1 个内置对照节点
    assert len(results) == _NODE_COUNT + 1
    by_name = {r["name"]: r for r in results}
    for name in names:
        assert name in by_name, f"缺少节点结果：{name}"
        assert by_name[name]["verdict"] in ("stable", "flaky", "dead")
        assert len(by_name[name]["attempts"]) == 3
    # progress 只数业务节点（对照节点不在并发进度回调里），total/done 均 5
    assert final["progress"]["done"] == _NODE_COUNT
    assert final["progress"]["total"] == _NODE_COUNT
    assert final["error"] is None

    verdicts = {r["name"]: r["verdict"] for r in results}
    alive_names = {
        name
        for name in names
        if verdicts.get(name) in ("stable", "flaky")
    }
    alive_count = len(alive_names)

    # -- c. 整合入库（only_alive：只收存活节点）---------------------------
    merge_resp = await client.post(
        "/api/merge-text",
        json={
            "task_id": task_id,
            "source": "e2e-test",
            "only_alive": True,
            "dry_run": False,
        },
    )
    assert merge_resp.status_code == 200, merge_resp.text
    applied = merge_resp.json()
    # added 数与测活结果严格一致：alive_count 个入库（dead 已被 only_alive
    # 过滤，不进 merge，故 skipped 只反映库内指纹重复——空库为 0）
    assert applied["added"] == alive_count
    assert applied["skipped"] == 0
    if alive_count:
        assert applied["backup_path"] is not None
        assert Path(applied["backup_path"]).is_file()
        assert str(data_dir) in applied["backup_path"], "备份必须落在临时 data_dir"
    else:
        assert applied["backup_path"] is None

    # -- d. 库内节点数 + 导出校验 -----------------------------------------
    nodes_resp = await client.get("/api/nodes")
    assert nodes_resp.status_code == 200
    library = nodes_resp.json()
    assert library["count"] == alive_count
    if alive_count:
        library_names = {n["name"] for n in library["nodes"]}
        assert library_names == alive_names
        # 凭据脱敏：对外响应不带 username/password
        for node in library["nodes"]:
            assert "username" not in node
            assert "password" not in node

    export_resp = await client.post("/api/export", json={"format": "clash"})
    assert export_resp.status_code == 200, export_resp.text
    exported = export_resp.json()
    assert exported["exported"] == alive_count

    out_path = Path(exported["path"])
    assert out_path.is_file(), "导出文件必须存在"
    assert out_path.name == "working-nodes.yaml"
    assert str(data_dir) in str(out_path), "导出必须落在临时 data_dir/output/"

    config = yaml.safe_load(out_path.read_text(encoding="utf-8"))

    # 节点全在（集合层面），emoji/竖线节点名无损
    out_names = [p["name"] for p in config["proxies"]]
    assert set(out_names) == alive_names
    assert len(out_names) == alive_count
    # 名字逐字符保留：导出的名字都能在测活结果里找到完全相同者
    for name in out_names:
        assert name in verdicts, f"导出节点名与测活结果不符：{name!r}"

    # 分组与规则：🚀 节点选择 / ♻️ 自动选择 在场，MATCH 走选择组
    groups = {g["name"]: g for g in config["proxy-groups"]}
    assert "🚀 节点选择" in groups
    assert "♻️ 自动选择" in groups
    assert groups["🚀 节点选择"]["type"] == "select"
    assert groups["♻️ 自动选择"]["type"] == "url-test"
    assert any(rule.startswith("MATCH,") for rule in config["rules"])
    match_rules = [r for r in config["rules"] if r.startswith("MATCH,")]
    assert match_rules == ["MATCH,🚀 节点选择"]

    # 网络状况报告：5 个全 dead 属于网络环境问题，不在本测试失败范围
    if alive_count == 0:
        print(
            "\n[e2e] 网络状况：5 个真实节点全部 dead（"
            "对照自检通过，结果可信，当前网络不可用或节点已失效）"
        )


@pytest.mark.slow
@pytest.mark.anyio
async def test_e2e_uses_isolated_data_dir(client: AsyncClient, data_dir: Path):
    """e2e 不得写真实 data/：库文件只存在于临时 data_dir。

    单独一个小流程验证隔离（1 个节点、attempts 走默认），做完清理。
    """
    proxies = _profile_proxies(1)
    text = yaml.safe_dump({"proxies": proxies}, allow_unicode=True, sort_keys=False)
    resp = await client.post(
        "/api/probe-text", json={"text": text, "source": "e2e-iso"}
    )
    assert resp.status_code == 200
    task_id = resp.json()["task_id"]
    final = await _poll_until_done(client, task_id)
    assert final["status"] == "done"
    assert final["report"]["self_check_passed"] is True

    merge_resp = await client.post(
        "/api/merge-text",
        json={"task_id": task_id, "source": "e2e-iso", "only_alive": True},
    )
    assert merge_resp.status_code == 200
    assert str(data_dir) in str(Path(merge_resp.json()["backup_path"]))

    # 库文件在临时 data_dir，真实 data/ 不被本次测试触碰
    assert (data_dir / "nodesift.db").is_file()
    assert (data_dir / "backups").is_dir()
