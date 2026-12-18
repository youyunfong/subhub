"""clash/mihomo 配置导出器。"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

import yaml

from .common import atomic_write_text

if TYPE_CHECKING:
    from ..model import Node

SELECT_GROUP = "🚀 节点选择"
AUTO_GROUP = "♻️ 自动选择"

# url-test 组的公共参数
_URL_TEST_PARAMS = {
    "url": "http://www.gstatic.com/generate_204",
    "interval": 300,
    "tolerance": 50,
}

# rules 固定：三条直连 + MATCH 走选择组
RULES = [
    "DOMAIN-SUFFIX,local,DIRECT",
    "IP-CIDR,127.0.0.0/8,DIRECT,no-resolve",
    "GEOIP,CN,DIRECT",
    f"MATCH,{SELECT_GROUP}",
]

# 地区识别规则：(地区组名, 名称包含子串列表)，顺序即匹配优先级。
# 名称里含这些子串之一即归入该地区；都不命中归 🌍 其他。
_REGION_TABLE: list[tuple[str, list[str]]] = [
    ("🇷🇴 罗马尼亚", ["bucharest", "🇷🇴RO"]),
    ("🇭🇰 香港", ["🇭🇰HK", "HK-"]),
    ("🇹🇼 台湾", ["🇹🇼TW"]),
    ("🇯🇵 日本", ["🇯🇵JP", "JP-"]),
    ("🇸🇬 新加坡", ["🇸🇬SG", "SG-"]),
    ("🇺🇸 美国", ["🇺🇸US", "US-"]),
    ("🇩🇪 德国", ["🇩🇪DE", "DE-"]),
    ("🇳🇱 荷兰", ["🇳🇱NL", "NL-"]),
    ("🇫🇷 法国", ["🇫🇷FR", "FR-"]),
    ("🇮🇹 意大利", ["🇮🇹IT", "IT-"]),
    ("🇧🇷 巴西", ["🇧🇷BR"]),
]

OTHER_GROUP = "🌍 其他"


def region_of(name: str) -> str:
    """从节点名识别地区组名（纯函数，大小写不敏感）。"""
    lowered = name.lower()
    for region, markers in _REGION_TABLE:
        if any(marker.lower() in lowered for marker in markers):
            return region
    return OTHER_GROUP


def _sort_key(node: Node) -> tuple[int, int]:
    """avg_latency_ms 升序、None 排最后的排序键。"""
    latency = node.avg_latency_ms
    return (0, latency) if latency is not None else (1, 0)


def export(nodes: list[Node], path: str) -> str:
    """把节点列表导出为 mihomo 可用的配置 yaml，返回写入路径。

    - proxies 按平均延迟升序（未测过的排最后）；
    - proxy-groups：🚀 节点选择（select，含自动选择 + 各地区组 + DIRECT）、
      ♻️ 自动选择（url-test，全部节点）、各地区组（url-test，仅该地区节点，
      只在有节点时生成）；
    - rules 固定三条直连 + MATCH。
    """
    from ..merger import node_to_mihomo_proxy

    ordered = sorted(nodes, key=_sort_key)
    proxies = [node_to_mihomo_proxy(n) for n in ordered]
    names = [p["name"] for p in proxies]

    # 按地区分组（保持延迟序）
    regions: dict[str, list[str]] = {}
    for name in names:
        regions.setdefault(region_of(name), []).append(name)
    region_groups = [
        {
            "name": region,
            "type": "url-test",
            "proxies": members,
            **_URL_TEST_PARAMS,
        }
        for region, members in regions.items()
    ]

    groups = [
        {
            "name": SELECT_GROUP,
            "type": "select",
            "proxies": [AUTO_GROUP]
            + [g["name"] for g in region_groups]
            + ["DIRECT"],
        },
        {
            "name": AUTO_GROUP,
            "type": "url-test",
            "proxies": list(names),
            **_URL_TEST_PARAMS,
        },
    ]
    groups.extend(region_groups)

    now = time.strftime("%Y-%m-%d %H:%M:%S")
    header = (
        f"# NodeSift 生成的 mihomo 配置\n"
        f"# 生成时间：{now}\n"
        f"# 节点数：{len(nodes)}\n"
    )
    config = {"proxies": proxies, "proxy-groups": groups, "rules": RULES}
    body = yaml.safe_dump(config, allow_unicode=True, sort_keys=False)
    return atomic_write_text(path, header + body)
