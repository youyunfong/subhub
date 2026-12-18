"""/api 路由：parse / probe / merge / checkup / nodes / removals / export / health / ws。

约定：
- 全部 async def，直接在事件循环线程访问 app.state.store（连接无跨线程共享）；
- 任何异常都包成 {"detail": str} 的 400/404/500，不裸抛；
- GET /api/nodes 不回传凭据（直接省略 username/password 字段）。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

from . import doctor
from .app import (
    APP_VERSION,
    TaskManager,
    start_checkup_task,
    start_probe_task,
)
from .exporters import export_base64list, export_clash, export_singbox
from .merger import apply_merge, merge
from .model import Node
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
        diff = merge(request.app.state.store, nodes, source)
        return {
            "added_names": list(diff.added_names),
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
        diff = merge(store, nodes, source)
        backup_path = apply_merge(store, diff, nodes, source, data_dir=data_dir)
        return {
            "added": len(diff.added_names),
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
    """从 store.all() 导出到 data/output/ 固定文件名。"""
    try:
        fmt = payload.get("format")
        if fmt not in _EXPORT_TABLE:
            raise ApiError(400, f"不支持的导出格式：{fmt}（可选 clash/base64/singbox）")
        writer, filename = _EXPORT_TABLE[fmt]
        nodes = request.app.state.store.all()
        path = f"{request.app.state.data_dir}/output/{filename}"
        result = writer(nodes, path)
        if isinstance(result, tuple):
            written, exported, skipped = str(result[0]), int(result[1]), int(result[2])
        else:
            written, exported, skipped = str(result), len(nodes), 0
        return {"path": written, "exported": exported, "skipped": skipped}
    except ApiError as exc:
        return _error(exc.status_code, exc.message)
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
