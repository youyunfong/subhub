"""节点统一模型：所有协议的订阅节点归一为同一个 Node 结构。"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field


@dataclass
class Node:
    """统一节点模型，字段与 SQLite nodes 表一一对应。"""

    name: str
    protocol: str
    server: str
    port: int
    username: str | None
    password: str | None
    extra: dict = field(default_factory=dict)
    fingerprint: str = ""
    first_seen: float = field(default_factory=lambda: time.time())
    last_alive: float | None = None
    avg_latency_ms: int | None = None
    fail_streak: int = 0
    sources: list[str] = field(default_factory=list)


def fingerprint_of(
    server: str,
    port: int,
    protocol: str,
    username: str | None,
    password: str | None,
) -> str:
    """计算节点指纹：sha256("server|port|protocol|username|password")。

    None 凭据以空串参与哈希，保证同地址同协议但凭据不同的节点指纹不同。
    """
    raw = "|".join(
        [
            str(server),
            str(port),
            str(protocol),
            username or "",
            password or "",
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def node_from_mihomo_proxy(proxy: dict, source: str) -> Node:
    """从 Clash/mihomo 的 proxies 条目构造 Node。

    name/type/server/port/username/password 进对应字段，其余字段进 extra。
    """
    known = {"name", "type", "server", "port", "username", "password"}
    extra = {k: v for k, v in proxy.items() if k not in known}
    username = proxy.get("username")
    password = proxy.get("password")
    return Node(
        name=str(proxy.get("name", "")),
        protocol=str(proxy.get("type", "")),
        server=str(proxy.get("server", "")),
        port=int(proxy.get("port", 0)),
        username=str(username) if username is not None else None,
        password=str(password) if password is not None else None,
        extra=extra,
        fingerprint=fingerprint_of(
            str(proxy.get("server", "")),
            int(proxy.get("port", 0)),
            str(proxy.get("type", "")),
            str(username) if username is not None else None,
            str(password) if password is not None else None,
        ),
        sources=[source],
    )
