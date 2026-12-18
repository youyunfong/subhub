"""疑似公共节点启发式：只根据节点名称里的公共频道/免费标记判断，不做联网验证。"""

from __future__ import annotations

import re

# (展示标签, 匹配规则)：标签直接给前端展示，作为命中的依据说明
_PUBLIC_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("TG@", re.compile(r"tg@", re.IGNORECASE)),
    ("t.me", re.compile(r"t\.me/", re.IGNORECASE)),
    ("telegram", re.compile(r"telegram", re.IGNORECASE)),
    ("免费", re.compile(r"免费")),
    ("公益", re.compile(r"公益")),
    ("free", re.compile(r"(?<![a-z])free(?![a-z])", re.IGNORECASE)),
    ("public", re.compile(r"(?<![a-z])public(?![a-z])", re.IGNORECASE)),
]


def public_signals(name: str) -> list[str]:
    """返回节点名里命中的公共/免费特征标签；空列表表示未命中。"""
    text = name or ""
    return [label for label, pattern in _PUBLIC_PATTERNS if pattern.search(text)]
