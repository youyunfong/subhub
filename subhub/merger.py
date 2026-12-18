"""订阅整合器：把一批 mihomo proxy 条目按指纹去重合并进节点库。

merge() 只算差异不写库（可先预览再决定是否落库），apply_merge() 才真正
写库；落库前先把 store.all() 快照到 data/backups/ 下，便于回滚。
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .model import Node, node_from_mihomo_proxy

if TYPE_CHECKING:
    from .store import Store

DEFAULT_DATA_DIR = Path("data")
"""数据目录约定：仓库根 data/（调用方也可显式传入其他目录）。"""


@dataclass
class MergeDiff:
    """一次 merge 的差异结果：新增/跳过明细 + 来源。"""

    added_nodes: list[dict]  # 新增节点的 mihomo proxy dict（原样保留）
    added_names: list[str]
    skipped_names: list[str]
    source: str


def node_to_mihomo_proxy(node: Node) -> dict:
    """Node -> mihomo proxies 条目（node_from_mihomo_proxy 的反函数）。

    name/protocol→type/server/port/username/password 进对应键，extra
    其余字段全平铺回 proxy；None 凭据不输出键（与解析侧行为对齐）。
    """
    proxy: dict = {}
    core = {"name", "type", "server", "port", "username", "password"}
    for key, value in node.extra.items():
        if key not in core:
            proxy[key] = value
    proxy["name"] = node.name
    proxy["type"] = node.protocol
    proxy["server"] = node.server
    proxy["port"] = node.port
    if node.username is not None:
        proxy["username"] = node.username
    if node.password is not None:
        proxy["password"] = node.password
    return proxy


def merge(store: Store, nodes: list[dict], source: str) -> MergeDiff:
    """对一批 mihomo proxy dict 计算合并差异，不写库。

    逐条 node_from_mihomo_proxy 建 Node（source 进 sources），指纹在库中
    已存在（或本批内重复出现）则跳过并记名，否则进 added。
    """
    added_nodes: list[dict] = []
    added_names: list[str] = []
    skipped_names: list[str] = []
    batch_seen: set[str] = set()

    for proxy in nodes:
        node = node_from_mihomo_proxy(proxy, source)
        if node.fingerprint in batch_seen or store.get(node.fingerprint) is not None:
            skipped_names.append(str(proxy.get("name", "")))
            continue
        batch_seen.add(node.fingerprint)
        added_nodes.append(dict(proxy))
        added_names.append(node.name)

    return MergeDiff(
        added_nodes=added_nodes,
        added_names=added_names,
        skipped_names=skipped_names,
        source=source,
    )


def snapshot_nodes(store: Store, data_dir: Path | str | None = None) -> Path:
    """把 store.all() 快照到 <data_dir>/backups/<毫秒时间戳>.json。

    data_dir 为 None 时用 DEFAULT_DATA_DIR；返回备份文件路径。
    """
    root = Path(data_dir) if data_dir is not None else DEFAULT_DATA_DIR
    backups = root / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    path = backups / f"{int(time.time() * 1000)}.json"
    payload = [asdict(n) for n in store.all()]
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def apply_merge(
    store: Store,
    diff: MergeDiff,
    nodes: list[dict],
    source: str,
    data_dir: Path | str | None = None,
) -> Path:
    """执行 merge 算出的差异：先快照备份，再 upsert added 部分。

    upsert 幂等（同指纹合并 sources、保留 first_seen），重复调用无副作用；
    diff.added_nodes 为空时按 added_names 从 nodes 里复原待写条目。
    返回备份文件路径。
    """
    backup_path = snapshot_nodes(store, data_dir)
    proxies = diff.added_nodes
    if not proxies:
        wanted = set(diff.added_names)
        proxies = [p for p in nodes if str(p.get("name", "")) in wanted]
    for proxy in proxies:
        store.upsert(node_from_mihomo_proxy(proxy, source))
    return backup_path
