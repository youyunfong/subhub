"""FastAPI 服务工厂：create_app 装配 Store/Prober/任务表并挂静态前端。

线程模型（Store 已冻结、sqlite3 连接默认 check_same_thread，决定了以下约定）：
- 主 Store 连接在 lifespan（事件循环线程）创建，只在事件循环线程使用：
  全部 /api 端点都是 async def，直接在循环线程内调用 store；
- 后台体检线程不碰主连接：自开私有 Store（SQLite WAL 支持多连接），用完即关；
- probe 后台线程完全不访问 store（prober.probe 只吃节点 dict 列表）。

后台任务状态（probe / checkup 共用一套）：TaskManager 内 dict[task_id ->
TaskState]，全部读写经 threading.Lock 串行，防止并发读写撕裂。
"""

from __future__ import annotations

import os
import sys
import threading
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.staticfiles import StaticFiles

from . import doctor
from .doctor import CheckupReport, run_checkup
from .prober import ProbeReport, Prober
from .store import Store

APP_VERSION = "0.1.0"

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = REPO_ROOT / "data"
DEFAULT_BIN_PATH = REPO_ROOT / "bin" / "mihomo.exe"


# ---------------------------------------------------------------------------
# 后台任务状态
# ---------------------------------------------------------------------------


@dataclass
class TaskState:
    """一个后台任务的瞬时状态（所有字段读写必须在 TaskManager 锁内）。"""

    kind: str  # 'probe' | 'checkup'
    status: str = "pending"  # 'pending' | 'running' | 'done' | 'failed'
    progress: dict = field(
        default_factory=lambda: {"done": 0, "total": 0, "last_name": None}
    )
    report: dict | None = None
    error: str | None = None


class TaskManager:
    """task_id -> TaskState 注册表：锁保护全部读写，防并发撕裂。"""

    def __init__(self) -> None:
        self._tasks: dict[str, TaskState] = {}
        self._lock = threading.Lock()

    def create(self, kind: str) -> str:
        """登记一个新任务，返回 task_id（uuid4 hex）。"""
        task_id = uuid.uuid4().hex
        with self._lock:
            self._tasks[task_id] = TaskState(kind=kind)
        return task_id

    def mark_running(self, task_id: str, total: int) -> None:
        with self._lock:
            state = self._tasks.get(task_id)
            if state is not None:
                state.status = "running"
                state.progress["total"] = int(total)

    def update_progress(self, task_id: str, done: int, total: int, last_name: str) -> None:
        """prober/doctor 的 on_progress 回调落点（在后台线程里被调）。"""
        with self._lock:
            state = self._tasks.get(task_id)
            if state is not None:
                state.progress.update(
                    {"done": int(done), "total": int(total), "last_name": last_name}
                )

    def finish(self, task_id: str, report: dict) -> None:
        with self._lock:
            state = self._tasks.get(task_id)
            if state is not None:
                state.status = "done"
                state.report = report

    def fail(self, task_id: str, error: str) -> None:
        with self._lock:
            state = self._tasks.get(task_id)
            if state is not None:
                state.status = "failed"
                state.error = error

    def snapshot(self, task_id: str) -> dict | None:
        """返回任务状态的 JSON 化拷贝；任务不存在返回 None。"""
        with self._lock:
            state = self._tasks.get(task_id)
            if state is None:
                return None
            return {
                "task_id": task_id,
                "kind": state.kind,
                "status": state.status,
                "progress": dict(state.progress),
                "report": state.report,
                "error": state.error,
            }


# ---------------------------------------------------------------------------
# 报告 -> dict 序列化
# ---------------------------------------------------------------------------


def probe_report_to_dict(report: ProbeReport) -> dict:
    """ProbeReport -> JSON dict（/api/probe 任务的 report 字段）。"""
    return {
        "results": [
            {
                "name": r.name,
                "verdict": r.verdict,
                "latency_ms": r.latency_ms,
                "attempts": list(r.attempts),
            }
            for r in report.results
        ],
        "self_check_passed": report.self_check_passed,
        "log_path": report.log_path,
    }


def checkup_report_to_dict(report: CheckupReport) -> dict:
    """CheckupReport -> JSON dict（/api/checkup 任务的 report 字段）。"""
    return {
        "probed": report.probed,
        "alive": report.alive,
        "flaky": report.flaky,
        "dead": report.dead,
        "removed": list(report.removed),
        "self_check_passed": report.self_check_passed,
    }


# ---------------------------------------------------------------------------
# 后台任务线程体（try/except 包死，失败写任务状态不崩线程）
# ---------------------------------------------------------------------------


def _probe_task_runner(task_id: str, prober: Prober, nodes: list[dict],
                       tasks: TaskManager) -> None:
    """后台线程：跑 prober.probe，进度与结果回写任务状态。"""
    try:
        tasks.mark_running(task_id, total=len(nodes))
        report = prober.probe(
            nodes,
            on_progress=lambda done, total, name: tasks.update_progress(
                task_id, done, total, name
            ),
        )
        tasks.finish(task_id, probe_report_to_dict(report))
    except Exception as exc:  # noqa: BLE001 - 后台线程绝不裸崩
        tasks.fail(task_id, f"{type(exc).__name__}: {exc}")


def _checkup_task_runner(task_id: str, db_path: str, prober: Prober,
                          tasks: TaskManager) -> None:
    """后台线程：私有 Store 连接跑 run_checkup，用完即关。"""
    store: Store | None = None
    try:
        store = Store(db_path)  # 本线程私有连接（WAL 多连接安全）
        tasks.mark_running(task_id, total=len(store.all()))
        report = run_checkup(
            store,
            prober,
            on_progress=lambda done, total, name: tasks.update_progress(
                task_id, done, total, name
            ),
        )
        tasks.finish(task_id, checkup_report_to_dict(report))
    except Exception as exc:  # noqa: BLE001
        tasks.fail(task_id, f"{type(exc).__name__}: {exc}")
    finally:
        if store is not None:
            try:
                store.close()
            except Exception:  # noqa: BLE001
                pass


def start_probe_task(app: FastAPI, nodes: list[dict]) -> str:
    """注册一个 probe 后台任务并立刻返回 task_id。"""
    tasks: TaskManager = app.state.tasks
    task_id = tasks.create("probe")
    threading.Thread(
        target=_probe_task_runner,
        args=(task_id, app.state.prober, nodes, tasks),
        daemon=True,
        name=f"nodesift-probe-{task_id[:8]}",
    ).start()
    return task_id


def start_checkup_task(app: FastAPI) -> str:
    """注册一个 checkup 后台任务并立刻返回 task_id。"""
    tasks: TaskManager = app.state.tasks
    task_id = tasks.create("checkup")
    threading.Thread(
        target=_checkup_task_runner,
        args=(task_id, app.state.db_path, app.state.prober, tasks),
        daemon=True,
        name=f"nodesift-checkup-{task_id[:8]}",
    ).start()
    return task_id


def _startup_checkup_runner(db_path: str, prober: Prober) -> None:
    """启动补跑体检（后台线程，不阻塞服务启动）。"""
    store: Store | None = None
    try:
        store = Store(db_path)
        run_checkup(store, prober)
    except Exception as exc:  # noqa: BLE001 - 补跑失败不致命
        print(
            f"[nodesift] 启动自动体检失败（可手动 POST /api/checkup 重试）：{exc}",
            file=sys.stderr,
        )
    finally:
        if store is not None:
            try:
                store.close()
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------------------
# 应用工厂
# ---------------------------------------------------------------------------


def _mount_frontend(app: FastAPI) -> None:
    """GET / 服务静态前端：dist 已构建则挂载，否则返回占位文本。"""
    dist = REPO_ROOT / "frontend" / "dist"
    if (dist / "index.html").is_file():
        app.mount("/", StaticFiles(directory=str(dist), html=True), name="frontend")
        return

    @app.get("/", include_in_schema=False)
    async def frontend_placeholder() -> PlainTextResponse:
        return PlainTextResponse("frontend not built yet")


def create_app(data_dir: str | None = None, bin_path: str | None = None) -> FastAPI:
    """构建 NodeSift FastAPI 应用。

    - data_dir：默认仓库根 data/，内含 nodesift.db、backups/、output/；
    - bin_path：默认仓库根 bin/mihomo.exe；
    - lifespan 启动开 Store、构造 Prober；体检过期则后台线程补跑；
      关闭时 store.close()。
    """
    from .api import api_router  # 延迟导入：api.py 顶层要 import 本模块

    resolved_data_dir = Path(data_dir) if data_dir else DEFAULT_DATA_DIR
    resolved_bin = str(bin_path) if bin_path else str(DEFAULT_BIN_PATH)
    db_path = str(resolved_data_dir / "nodesift.db")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        os.makedirs(resolved_data_dir, exist_ok=True)
        store = Store(db_path)
        app.state.store = store
        app.state.prober = Prober(resolved_bin)
        app.state.tasks = TaskManager()
        app.state.db_path = db_path
        app.state.data_dir = str(resolved_data_dir)
        app.state.version = APP_VERSION

        if doctor.is_overdue(store):
            threading.Thread(
                target=_startup_checkup_runner,
                args=(db_path, app.state.prober),
                daemon=True,
                name="nodesift-startup-checkup",
            ).start()

        yield
        store.close()

    app = FastAPI(title="NodeSift", version=APP_VERSION, lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def _validation_handler(request: Request, exc: RequestValidationError):
        """请求体结构错误 -> 400 {"detail": str}（不用默认 422）。"""
        return JSONResponse(
            status_code=400,
            content={"detail": f"请求体格式错误：{exc}"},
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        """兜底：任何裸异常都包成 500 {"detail": str}。"""
        return JSONResponse(
            status_code=500,
            content={"detail": f"{type(exc).__name__}: {exc}"},
        )

    app.include_router(api_router)
    _mount_frontend(app)
    return app
