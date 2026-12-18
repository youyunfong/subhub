"""/api 路由：parse / probe / probe-text / merge / merge-text / checkup /
nodes / removals / export / home / health / ws。

约定：
- 全部 async def，直接在事件循环线程访问 app.state.store（连接无跨线程共享）；
- 任何异常都包成 {"detail": str} 的 400/404/500，不裸抛；
- GET /api/nodes 不回传凭据（直接省略 username/password 字段）；
- probe-text/merge-text 的完整节点（含凭据）只在服务端内存流转：
  detect 之后暂存 _TEXT_STASH，入库后即弃，绝不出现在任何响应体。
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

from . import doctor, savedialog
from .app import (
    APP_VERSION,
    TaskManager,
    start_checkup_task,
    start_probe_task,
)
from .exporters import export_base64list, export_clash, export_singbox
from .exporters.clash import region_of
from .merger import apply_merge, merge
from .model import Node
from .public_detect import public_signals
from .sniffers.detect import detect

api_router = APIRouter(prefix="/api")

# parse 预览上限：超过 50 个节点只回前 50 个的摘要
_PREVIEW_LIMIT = 50

# export format -> (writer, 固定文件名)
_EXPORT_TABLE: dict[str, tuple[Any, str]] = {
    "clash": (export_clash, "working-nodes.yaml"),
    "base64": (export_base64list, "nodes.txt"),
    "singbox": (export_singbox, "singbox.json"),
}

# choose_path=true 时系统“另存为”对话框的参数
_EXPORT_DIALOG_META: dict[str, dict[str, Any]] = {
    "clash": {
        "title": "导出 Clash 配置",
        "defaultextension": ".yaml",
        "filetypes": [("Clash 配置 (*.yaml)", "*.yaml"), ("所有文件 (*.*)", "*.*")],
    },
    "base64": {
        "title": "导出 Base64 订阅",
        "defaultextension": ".txt",
        "filetypes": [("Base64 节点列表 (*.txt)", "*.txt"), ("所有文件 (*.*)", "*.*")],
    },
    "singbox": {
        "title": "导出 sing-box 配置",
        "defaultextension": ".json",
        "filetypes": [("sing-box 配置 (*.json)", "*.json"), ("所有文件 (*.*)", "*.*")],
    },
}


class ApiError(Exception):
    """端点内可预期失败：包成对应状态码的 {"detail": str}。"""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def _error(status_code: int, message: str) -> JSONResponse:
    """统一错误响应体。"""
    return JSONResponse(status_code=status_code, content={"detail": message})


def _require_nodes(items: Any) -> list[dict]:
    """校验请求体 nodes 字段：必须是 dict 列表，且每条有 name/server。"""
    if not isinstance(items, list) or not all(isinstance(n, dict) for n in items):
        raise ApiError(400, "nodes 必须是 mihomo proxy dict 列表")
    for n in items:
        if "name" not in n or "server" not in n:
            raise ApiError(400, "每个节点必须至少含 name 和 server 字段")
        for key in ("name", "server", "type", "port"):
            if key in n and not isinstance(n[key], (str, int, float, bool)):
                raise ApiError(400, f"节点字段 {key} 类型非法")
    return items


def _node_public(node: Node) -> dict:
    """Node -> 对外安全 dict（凭据字段整体省略）。"""
    return {
        "name": node.name,
        "protocol": node.protocol,
        "server": node.server,
        "port": node.port,
        "fingerprint": node.fingerprint,
        "first_seen": node.first_seen,
        "last_alive": node.last_alive,
        "avg_latency_ms": node.avg_latency_ms,
        "fail_streak": node.fail_streak,
        "sources": list(node.sources),
    }


# 首页主文件头里的节点数（# 节点数：8）
_FILE_NODE_COUNT_RE = re.compile(r"(?m)^#\s*节点数[：:]\s*(\d+)")


def _valid_node(node: Node) -> bool:
    """最近一次体检成功（成功会清零 fail_streak 并写 last_alive）。"""
    return node.fail_streak == 0 and node.last_alive is not None


# -- parse -------------------------------------------------------------------


@api_router.post("/parse")
async def parse_text(payload: dict) -> dict:
    """识别粘贴文本/URL，返回 kind/node_count/来源/note + 前 50 节点预览。

    预览条目只有 name/type/server/port，凭据一律不回传。
    """
    try:
        text = payload.get("text")
        if text is None or not isinstance(text, str) or not text.strip():
            return {
                "kind": "unknown",
                "node_count": 0,
                "downloaded_from": None,
                "note": "输入为空",
                "nodes_preview": [],
            }
        result = detect(text)
        preview = [
            {
                "name": str(n.get("name", "")),
                "type": str(n.get("type", "")),
                "server": str(n.get("server", "")),
                "port": n.get("port"),
            }
            for n in result.nodes[:_PREVIEW_LIMIT]
        ]
        return {
            "kind": result.kind,
            "node_count": len(result.nodes),
            "downloaded_from": result.downloaded_from,
            "note": result.note,
            "nodes_preview": preview,
        }
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001
        return _error(400, f"解析失败：{type(exc).__name__}: {exc}")  # type: ignore[return-value]


# -- probe -------------------------------------------------------------------


@api_router.post("/probe")
async def start_probe(payload: dict, request: Request) -> dict:
    """启动后台探测任务：nodes 是 mihomo proxy dict 列表。"""
    try:
        nodes = _require_nodes(payload.get("nodes"))
        if not nodes:
            raise ApiError(400, "nodes 不能为空")
        task_id = start_probe_task(request.app, nodes)
        return {"task_id": task_id}
    except ApiError as exc:
        return _error(exc.status_code, exc.message)
    except Exception as exc:  # noqa: BLE001
        return _error(500, f"{type(exc).__name__}: {exc}")


# probe-text 暂存：task_id -> 完整节点列表（凭据只在服务端内存流转，不回传前端）
_TEXT_STASH: dict[str, list[dict]] = {}
_STASH_LOCK = asyncio.Lock()


@api_router.post("/probe-text")
async def start_probe_text(payload: dict, request: Request) -> dict:
    """从粘贴文本一步启动测活：detect 解析 + 建 probe 任务。

    背景：/api/parse 只回脱敏 preview，前端拿不到含凭据的完整节点，
    无法直接调 /api/probe 或 /api/merge。该端点在服务端 detect(text)
    得到完整 proxy 列表，暂存到内存（task_id 索引），再建探测任务。
    返回 task_id + 与当前库的差异预览（added/skipped）。

    body: {"text": str, "source": str}
    """
    try:
        text = payload.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ApiError(400, "text 必须是非空字符串")
        source = payload.get("source")
        if not isinstance(source, str) or not source.strip():
            raise ApiError(400, "source 必须是非空字符串")

        result = detect(text)
        if not result.nodes:
            raise ApiError(400, result.note or "无法识别输入内容")
        nodes = _require_nodes(result.nodes)

        diff = merge(request.app.state.store, nodes, source)
        task_id = start_probe_task(request.app, nodes)
        async with _STASH_LOCK:
            _TEXT_STASH[task_id] = list(nodes)
        return {
            "task_id": task_id,
            "kind": result.kind,
            "node_count": len(nodes),
            "downloaded_from": result.downloaded_from,
            "note": result.note,
            "added_names": list(diff.added_names),
            "skipped_names": list(diff.skipped_names),
        }
    except ApiError as exc:
        return _error(exc.status_code, exc.message)
    except Exception as exc:  # noqa: BLE001
        return _error(500, f"{type(exc).__name__}: {exc}")


@api_router.post("/merge-text")
async def merge_text(payload: dict, request: Request) -> dict:
    """把 probe-text 暂存的完整节点合并入库（凭据全程不出服务端）。

    body: {"task_id": str, "source": str, "only_alive": bool, "dry_run": bool,
           "overwrite": bool}
    - 任务未 done -> 400；stash 不存在 -> 404；
    - only_alive=true 只合并存活（stable/flaky）节点；
    - overwrite=true 对同指纹已有节点执行覆盖，但仅限本次测活存活
      （stable/flaky）的节点，且保留原健康状态与旧 extra 字段；
    - dry_run=true 只返回 added/overwritten/skipped 预览不写库（backup_path=null）。
    """
    try:
        task_id = payload.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            raise ApiError(400, "task_id 必须是非空字符串")
        source = payload.get("source")
        if not isinstance(source, str) or not source.strip():
            raise ApiError(400, "source 必须是非空字符串")

        async with _STASH_LOCK:
            nodes = _TEXT_STASH.get(task_id)
        if not nodes:
            raise ApiError(404, f"找不到测活会话：{task_id}（可能已入库）")

        snapshot = request.app.state.tasks.snapshot(task_id)
        if snapshot is None or snapshot.get("status") != "done":
            raise ApiError(400, "测活任务未完成，不能入库")

        report = snapshot.get("report") or {}
        alive = {
            str(r.get("name", ""))
            for r in report.get("results", [])
            if r.get("verdict") in ("stable", "flaky")
        }
        nodes = list(nodes)
        if payload.get("only_alive") and snapshot.get("report") is not None:
            nodes = [p for p in nodes if str(p.get("name", "")) in alive]

        store = request.app.state.store
        diff = merge(
            store,
            nodes,
            source,
            overwrite=bool(payload.get("overwrite")),
            alive_names=alive,
        )
        if payload.get("dry_run"):
            return {
                "added": len(diff.added_names),
                "overwritten": len(diff.overwritten_names),
                "skipped": len(diff.skipped_names),
                "backup_path": None,
            }
        backup_path = None
        has_writes = bool(diff.added_names or diff.overwritten_names)
        if has_writes:
            backup_path = apply_merge(
                store, diff, nodes, source, data_dir=request.app.state.data_dir
            )
        # upsert 之后回写延迟（早退分支的重复节点也已在库, 同样能查到）
        for r in report.get("results", []):
            if r.get("verdict") in ("stable", "flaky") and r.get("latency_ms") is not None:
                fp = store.fingerprint_by_name(str(r.get("name", "")))
                if fp:
                    store.record_success(fp, int(r["latency_ms"]))
        async with _STASH_LOCK:
            _TEXT_STASH.pop(task_id, None)
        if not has_writes:
            return {
                "added": 0,
                "overwritten": 0,
                "skipped": len(diff.skipped_names),
                "backup_path": None,
            }
        return {
            "added": len(diff.added_names),
            "overwritten": len(diff.overwritten_names),
            "skipped": len(diff.skipped_names),
            "backup_path": str(backup_path),
        }
    except ApiError as exc:
        return _error(exc.status_code, exc.message)
    except Exception as exc:  # noqa: BLE001
        return _error(500, f"{type(exc).__name__}: {exc}")


@api_router.get("/probe/{task_id}")
async def get_probe(task_id: str, request: Request):
    """查任务状态；done 时 report 含逐节点 verdict/latency 与 self_check。"""
    tasks: TaskManager = request.app.state.tasks
    try:
        snapshot = tasks.snapshot(task_id)
    except Exception as exc:  # noqa: BLE001
        return _error(500, f"{type(exc).__name__}: {exc}")
    if snapshot is None:
        return _error(404, f"任务不存在：{task_id}")
    return snapshot


# -- merge -------------------------------------------------------------------


@api_router.post("/merge")
async def merge_preview(payload: dict, request: Request) -> dict:
    """合并预览：算差异不写库。"""
    try:
        nodes = _require_nodes(payload.get("nodes"))
        source = payload.get("source")
        if not isinstance(source, str) or not source.strip():
            raise ApiError(400, "source 必须是非空字符串")
        diff = merge(
            request.app.state.store,
            nodes,
            source,
            overwrite=bool(payload.get("overwrite")),
        )
        return {
            "added_names": list(diff.added_names),
            "overwritten_names": list(diff.overwritten_names),
            "skipped_names": list(diff.skipped_names),
            "source": diff.source,
        }
    except ApiError as exc:
        return _error(exc.status_code, exc.message)
    except Exception as exc:  # noqa: BLE001
        return _error(500, f"{type(exc).__name__}: {exc}")


@api_router.post("/merge/apply")
async def merge_apply(payload: dict, request: Request) -> dict:
    """执行合并：内部重新 merge + apply_merge，返回 added/skipped/备份路径。"""
    try:
        nodes = _require_nodes(payload.get("nodes"))
        source = payload.get("source")
        if not isinstance(source, str) or not source.strip():
            raise ApiError(400, "source 必须是非空字符串")
        store = request.app.state.store
        data_dir = request.app.state.data_dir
        diff = merge(store, nodes, source, overwrite=bool(payload.get("overwrite")))
        backup_path = apply_merge(store, diff, nodes, source, data_dir=data_dir)
        return {
            "added": len(diff.added_names),
            "overwritten": len(diff.overwritten_names),
            "skipped": len(diff.skipped_names),
            "backup_path": str(backup_path),
        }
    except ApiError as exc:
        return _error(exc.status_code, exc.message)
    except Exception as exc:  # noqa: BLE001
        return _error(500, f"{type(exc).__name__}: {exc}")


# -- checkup -----------------------------------------------------------------


@api_router.post("/checkup")
async def start_checkup(request: Request) -> dict:
    """启动全库体检后台任务（复用 probe 任务状态结构）。"""
    try:
        task_id = start_checkup_task(request.app)
        return {"task_id": task_id}
    except Exception as exc:  # noqa: BLE001
        return _error(500, f"{type(exc).__name__}: {exc}")


# -- nodes / removals ----------------------------------------------------------


@api_router.get("/nodes")
async def list_nodes(request: Request) -> dict:
    """库内全部节点；凭据字段（username/password）直接省略。"""
    try:
        nodes = request.app.state.store.all()
        return {"nodes": [_node_public(n) for n in nodes], "count": len(nodes)}
    except Exception as exc:  # noqa: BLE001
        return _error(500, f"{type(exc).__name__}: {exc}")


@api_router.delete("/nodes/{fingerprint}")
async def remove_node(fingerprint: str, request: Request) -> dict:
    """按指纹手动移除节点（reason=manual）。"""
    try:
        store = request.app.state.store
        if store.get(fingerprint) is None:
            return _error(404, f"节点不存在：{fingerprint}")
        store.remove(fingerprint, reason={"manual": True})
        return {"removed": fingerprint}
    except Exception as exc:  # noqa: BLE001
        return _error(500, f"{type(exc).__name__}: {exc}")


@api_router.get("/removals")
async def list_removals(request: Request) -> dict:
    """删除历史，按时间倒序。"""
    try:
        return {"removals": request.app.state.store.removed_history()}
    except Exception as exc:  # noqa: BLE001
        return _error(500, f"{type(exc).__name__}: {exc}")


# -- export -------------------------------------------------------------------


@api_router.post("/export")
async def export_nodes(payload: dict, request: Request) -> dict:
    """导出节点库。

    - 默认写 data/output/ 固定文件名（供测试/内部调用）；
    - choose_path=true：弹系统“另存为”对话框选位置（默认桌面目录），
      取消返回 {"cancelled": true, ...}；clash 格式成功导出后
      会同时记为首页“主文件”。
    """
    try:
        fmt = payload.get("format")
        if fmt not in _EXPORT_TABLE:
            raise ApiError(400, f"不支持的导出格式：{fmt}（可选 clash/base64/singbox）")
        writer, filename = _EXPORT_TABLE[fmt]
        store = request.app.state.store
        nodes = store.all()
        choose_path = bool(payload.get("choose_path"))
        if choose_path:
            meta = _EXPORT_DIALOG_META[fmt]
            chosen = await asyncio.to_thread(
                savedialog.ask_save_path,
                title=meta["title"],
                initial_dir=savedialog.desktop_dir(),
                initial_file=filename,
                defaultextension=meta["defaultextension"],
                filetypes=meta["filetypes"],
            )
            if not chosen:
                return {"cancelled": True, "path": None, "exported": 0, "skipped": 0}
            path = str(chosen)
        else:
            path = f"{request.app.state.data_dir}/output/{filename}"
        result = writer(nodes, path)
        if isinstance(result, tuple):
            written, exported, skipped = str(result[0]), int(result[1]), int(result[2])
        else:
            written, exported, skipped = str(result), len(nodes), 0
        if choose_path and fmt == "clash":
            store.set_meta("main_file_path", str(Path(written).resolve()))
        return {"path": written, "exported": exported, "skipped": skipped}
    except ApiError as exc:
        return _error(exc.status_code, exc.message)
    except Exception as exc:  # noqa: BLE001
        return _error(500, f"{type(exc).__name__}: {exc}")


# -- home dashboard --------------------------------------------------------------


@api_router.get("/home")
async def home(request: Request) -> dict:
    """首页概览：主文件信息、有效节点统计、地区分布、节点速度与公共标记。"""
    try:
        store = request.app.state.store
        nodes = store.all()

        rows = []
        for node in nodes:
            signals = public_signals(node.name)
            rows.append(
                {
                    **_node_public(node),
                    "region": region_of(node.name),
                    "valid": _valid_node(node),
                    "suspected_public": bool(signals),
                    "public_signals": signals,
                }
            )

        valid_rows = [r for r in rows if r["valid"]]
        latencies = [
            r["avg_latency_ms"]
            for r in valid_rows
            if r["avg_latency_ms"] is not None
        ]
        avg_latency_ms = round(sum(latencies) / len(latencies)) if latencies else None
        fastest = min(
            (r for r in valid_rows if r["avg_latency_ms"] is not None),
            key=lambda r: r["avg_latency_ms"],
            default=None,
        )

        grouped: dict[str, dict[str, Any]] = {}
        for row in rows:
            item = grouped.setdefault(
                row["region"],
                {"region": row["region"], "total": 0, "valid": 0, "_latencies": []},
            )
            item["total"] += 1
            if row["valid"]:
                item["valid"] += 1
                if row["avg_latency_ms"] is not None:
                    item["_latencies"].append(row["avg_latency_ms"])
        regions = []
        for item in grouped.values():
            lats = item.pop("_latencies")
            item["avg_latency_ms"] = round(sum(lats) / len(lats)) if lats else None
            regions.append(item)
        regions.sort(key=lambda item: (-item["total"], item["region"]))

        # 节点列表按延迟升序（未测/无延迟排最后）
        rows.sort(
            key=lambda row: (
                (0, row["avg_latency_ms"])
                if row["avg_latency_ms"] is not None
                else (1, 0)
            )
        )

        saved_main = store.get_meta("main_file_path")
        if isinstance(saved_main, str) and saved_main.strip():
            file_path = Path(saved_main)
        else:
            file_path = (
                Path(request.app.state.data_dir)
                / "output"
                / _EXPORT_TABLE["clash"][1]
            )
        main_file: dict[str, Any] = {
            "exists": file_path.is_file(),
            "format": "clash",
            "filename": file_path.name,
            "path": str(file_path),
            "updated_at": None,
            "size": None,
            "node_count": None,
        }
        if main_file["exists"]:
            stat = file_path.stat()
            text = file_path.read_text(encoding="utf-8", errors="replace")
            count_match = _FILE_NODE_COUNT_RE.search(text)
            main_file.update(
                {
                    "updated_at": stat.st_mtime,
                    "size": stat.st_size,
                    "node_count": int(count_match.group(1)) if count_match else None,
                }
            )

        return {
            "main_file": main_file,
            "last_checkup": store.get_last_checkup(),
            "overdue": doctor.is_overdue(store),
            "summary": {
                "total": len(rows),
                "valid": len(valid_rows),
                "suspected_public": sum(1 for r in rows if r["suspected_public"]),
                "avg_latency_ms": avg_latency_ms,
                "fastest": (
                    {
                        "name": fastest["name"],
                        "latency_ms": fastest["avg_latency_ms"],
                        "region": fastest["region"],
                    }
                    if fastest
                    else None
                ),
                "regions": len(regions),
            },
            "regions": regions,
            "nodes": rows,
        }
    except Exception as exc:  # noqa: BLE001
        return _error(500, f"{type(exc).__name__}: {exc}")


# -- health -------------------------------------------------------------------


@api_router.get("/health")
async def health(request: Request) -> dict:
    """服务健康概览：最近体检时间、是否过期、节点数、版本。"""
    try:
        store = request.app.state.store
        return {
            "last_checkup": store.get_last_checkup(),
            # 走模块属性调用（非 from-import 绑定），保证可被单测按需替换
            "overdue": doctor.is_overdue(store),
            "node_count": len(store.all()),
            "version": APP_VERSION,
        }
    except Exception as exc:  # noqa: BLE001
        return _error(500, f"{type(exc).__name__}: {exc}")


# -- WebSocket ----------------------------------------------------------------


@api_router.websocket("/ws/{task_id}")
async def task_ws(websocket: WebSocket, task_id: str) -> None:
    """每秒推送任务状态 JSON；done/failed 后推一条即关闭。

    前端也可直接轮询 GET /api/probe/{task_id}，WS 只是增强通道。
    """
    await websocket.accept()
    tasks: TaskManager = websocket.app.state.tasks
    try:
        while True:
            snapshot = tasks.snapshot(task_id)
            if snapshot is None:
                await websocket.send_json({"error": f"任务不存在：{task_id}"})
                await websocket.close(code=1008)
                return
            await websocket.send_json(snapshot)
            if snapshot["status"] in ("done", "failed"):
                await websocket.close()
                return
            await asyncio.sleep(1.0)
    except WebSocketDisconnect:
        return
    except Exception as exc:  # noqa: BLE001
        # 客户端半途断开等情形：静默收尾，不裸抛
        try:
            await websocket.send_json({"error": f"{type(exc).__name__}: {exc}"})
            await websocket.close()
        except Exception:  # noqa: BLE001
            return
