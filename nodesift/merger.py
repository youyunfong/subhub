"""订阅整合器：把一批 mihomo proxy 条目按指纹去重合并进节点库。

merge() 只算差异不写库（可先预览再决定是否落库），apply_merge() 才真正
写库；落库前先把 store.all() 快照到 data/backups/ 下，便于回滚。
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .model import Node, node_from_mihomo_proxy

if TYPE_CHECKING:
    from .store import Store

DEFAULT_DATA_DIR = Path("data")
"""数据目录约定：仓库根 data/（调用方也可显式传入其他目录）。"""


@dataclass
class MergeDiff:
    """一次 merge 的差异结果：新增/覆盖/跳过明细 + 来源。"""

    added_nodes: list[dict]  # 新增节点的 mihomo proxy dict（原样保留）
    added_names: list[str]
    skipped_names: list[str]
    source: str
    # 覆盖已有节点：合并后的完整 Node（保留健康状态，见 merge() 说明）
    overwritten_names: list[str] = field(default_factory=list)
    overwrite_nodes: list[Node] = field(default_factory=list)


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


def merge(
    store: Store,
    nodes: list[dict],
    source: str,
    *,
    overwrite: bool = False,
    alive_names: set[str] | None = None,
) -> MergeDiff:
    """对一批 mihomo proxy dict 计算合并差异，不写库。

    逐条 node_from_mihomo_proxy 建 Node（source 进 sources），指纹在库中
    已存在（或本批内重复出现）则跳过并记名，否则进 added。

    overwrite=True 时对库中同指纹节点生成覆盖项：
    - 仅当该节点在 alive_names 中（alive_names=None 表示不限制，传空集合
      表示全部不允许）才覆盖；
    - 保留原节点 first_seen / last_alive / avg_latency_ms / fail_streak；
    - extra 以旧字段打底、新字段叠加（新值优先），避免不完整的新配置把
      旧传输参数冲掉；name 优先用新节点的非空名称；
    - sources 取旧 ∪ 新。
    """
    added_nodes: list[dict] = []
    added_names: list[str] = []
    skipped_names: list[str] = []
    overwritten_names: list[str] = []
    overwrite_nodes: list[Node] = []
    batch_seen: set[str] = set()

    for proxy in nodes:
        node = node_from_mihomo_proxy(proxy, source)
        name = str(proxy.get("name", ""))
        if node.fingerprint in batch_seen:
            skipped_names.append(name)
            continue
        existing = store.get(node.fingerprint)
        if existing is None:
            batch_seen.add(node.fingerprint)
            added_nodes.append(dict(proxy))
            added_names.append(node.name)
            continue
        if overwrite and (alive_names is None or node.name in alive_names):
            batch_seen.add(node.fingerprint)
            merged = Node(
                name=node.name or existing.name,
                protocol=existing.protocol,
                server=existing.server,
                port=existing.port,
                username=existing.username,
                password=existing.password,
                extra={**existing.extra, **node.extra},
                fingerprint=existing.fingerprint,
                first_seen=existing.first_seen,
                last_alive=existing.last_alive,
                avg_latency_ms=existing.avg_latency_ms,
                fail_streak=existing.fail_streak,
                sources=list(dict.fromkeys(existing.sources + node.sources)),
            )
            overwrite_nodes.append(merged)
            overwritten_names.append(merged.name)
            continue
        skipped_names.append(name)

    return MergeDiff(
        added_nodes=added_nodes,
        added_names=added_names,
        skipped_names=skipped_names,
        source=source,
        overwritten_names=overwritten_names,
        overwrite_nodes=overwrite_nodes,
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
    """执行 merge 算出的差异：先快照备份，再 upsert added 与 overwrite 部分。

    upsert 幂等（同指纹合并 sources、保留 first_seen），重复调用无副作用；
    diff.added_nodes 为空时按 added_names 从 nodes 里复原待写条目。
    返回备份文件路径。
    """
    backup_path = snapshot_nodes(store, data_dir)
    proxies = diff.added_nodes
    if not proxies and diff.added_names:
        wanted = set(diff.added_names)
        proxies = [p for p in nodes if str(p.get("name", "")) in wanted]
    for proxy in proxies:
        store.upsert(node_from_mihomo_proxy(proxy, source))
    for node in diff.overwrite_nodes:
        store.upsert(node)
    return backup_path
