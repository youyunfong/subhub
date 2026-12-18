"""python -m nodesift 入口：起本地 FastAPI 服务（只绑 127.0.0.1）。

    python -m nodesift [--port 9938] [--data-dir data] [--bin-path bin/mihomo.exe]
"""

from __future__ import annotations

import argparse
import os

import uvicorn

from .app import DEFAULT_BIN_PATH, DEFAULT_DATA_DIR, create_app


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="nodesift",
        description="NodeSift 本地订阅/节点体检服务（仅绑定 127.0.0.1）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=9938,
        help="监听端口（默认 9938）",
    )
    parser.add_argument(
        "--data-dir",
        default=str(DEFAULT_DATA_DIR),
        help=f"数据目录（默认 {DEFAULT_DATA_DIR}）",
    )
    parser.add_argument(
        "--bin-path",
        default=str(DEFAULT_BIN_PATH),
        help="mihomo 核心路径（默认 bin/mihomo.exe）",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = _parse_args(argv)
    os.makedirs(args.data_dir, exist_ok=True)
    app = create_app(data_dir=args.data_dir, bin_path=args.bin_path)
    uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
