"""识别器入口：把用户粘贴的任意文本判别为订阅/节点格式并解析出节点列表。

判别顺序：
a. 输入像 URL -> 下载后走 b-e；
b. clash-yaml（yaml.safe_load 且含 proxies 列表）；
c. singbox-json（json.loads 且 outbounds 含代理条目）；
d. base64-subscription（解码后是节点 URI 行，可嵌套至多 2 层）；
e. node-uri（单行或多行节点 URI）。

全程不抛异常：任何失败都归入 skip，note 里给一句人话说明。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import requests

from .subscription import (
    try_base64_subscription,
    try_clash_yaml,
    try_singbox_json,
)
from .uri import looks_like_node_uri, parse_uri

_KIND_CLASH = "clash-yaml"
_KIND_SINGBOX = "singbox-json"
_KIND_BASE64 = "base64-subscription"
_KIND_NODE_URI = "node-uri"
_KIND_UNKNOWN = "unknown"

_URL_RE = re.compile(r"^https?://\S+$", re.IGNORECASE)
_TIMEOUT = 30  # 秒


@dataclass
class DetectResult:
    """detect() 的结果：识别类型 + 节点列表 + 来源与说明。"""

    kind: str = _KIND_UNKNOWN  # clash-yaml | singbox-json | base64-subscription | node-uri | unknown
    nodes: list[dict] = field(default_factory=list)  # mihomo proxies 同构条目
    downloaded_from: str | None = None  # 内容来自下载时记录 URL
    note: str | None = None  # 识别失败/部分跳过时的一句人话说明


# ---------------------------------------------------------------------------
# 内部判别（针对已拿到的文本内容）
# ---------------------------------------------------------------------------


def _detect_content(text: str) -> DetectResult:
    """对一段已知内容跑 b-e 判别。"""
    # b. clash-yaml
    hit = try_clash_yaml(text)
    if hit is not None:
        nodes, skipped = hit
        return _result(_KIND_CLASH, nodes, skipped)

    # c. singbox-json
    hit = try_singbox_json(text)
    if hit is not None:
        nodes, skipped = hit
        return _result(_KIND_SINGBOX, nodes, skipped)

    # d. base64-subscription
    hit = try_base64_subscription(text)
    if hit is not None:
        nodes, skipped = hit
        return _result(_KIND_BASE64, nodes, skipped)

    # e. node-uri（单行或多行）
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    uri_lines = [ln for ln in lines if looks_like_node_uri(ln)]
    if uri_lines:
        nodes: list[dict] = []
        skipped = 0
        for ln in uri_lines:
            proxy = parse_uri(ln)
            if proxy is not None:
                nodes.append(proxy)
            else:
                skipped += 1
        skipped += len(lines) - len(uri_lines)
        if nodes:
            return _result(_KIND_NODE_URI, nodes, skipped)
        return DetectResult(
            kind=_KIND_UNKNOWN,
            note=f"看起来是节点 URI，但 {len(uri_lines)} 行全部解析失败",
        )

    # 全都不像
    return DetectResult(kind=_KIND_UNKNOWN, note="无法识别输入内容：既不是订阅也不是节点 URI")


def _result(kind: str, nodes: list[dict], skipped: int) -> DetectResult:
    """组装结果，skipped>0 时在 note 里报跳过行数。"""
    note = None
    if skipped:
        note = f"识别出 {len(nodes)} 个节点，跳过 {skipped} 行无法解析"
    return DetectResult(kind=kind, nodes=nodes, note=note)


# ---------------------------------------------------------------------------
# URL 判别与下载
# ---------------------------------------------------------------------------


def _looks_like_url(text: str) -> bool:
    """输入是否像一个可下载的 http(s) URL（而非 http 节点 URI）。

    http://user:pass@1.2.3.4:8080 这类节点带 userinfo@ 且端口明显，
    不当作订阅 URL 下载。带路径/查询参数或常见域名的才像订阅。
    """
    stripped = text.strip()
    if "\n" in stripped:
        return False  # 多行内容整体不可能是 URL
    if not _URL_RE.match(stripped):
        return False
    if looks_like_node_uri(stripped):
        return False  # 节点 URI 优先，不当订阅下载
    try:
        parts = urlsplit(stripped)
    except ValueError:
        return False
    host = parts.hostname
    return bool(host and "." in host)


def _download(url: str) -> tuple[str | None, str | None]:
    """下载 URL 内容，trust_env=False 防走系统代理。

    返回 (content, error)；成功时 error 为 None，失败时 content 为 None。
    """
    try:
        session = requests.Session()
        session.trust_env = False
        resp = session.get(
            url,
            timeout=_TIMEOUT,
            headers={"User-Agent": "clash-verge/1.7.7"},
        )
        resp.raise_for_status()
        # text/plain 常不带 charset，requests 会按 ISO-8859-1 解码，把 UTF-8
        # 的 emoji/中文变成非法控制字符导致 YAML 解析失败；无 charset 时优先 UTF-8。
        ctype = str(resp.headers.get("Content-Type", ""))
        if "charset=" not in ctype.lower():
            try:
                return resp.content.decode("utf-8-sig"), None
            except UnicodeDecodeError:
                pass
        return resp.text, None
    except requests.RequestException as exc:
        return None, f"下载失败：{type(exc).__name__}: {exc}"


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def detect(text: str) -> DetectResult:
    """判别任意输入文本/URL 是哪种订阅/节点格式并解析出节点。

    - 输入是 http(s) URL 时先下载（30s 超时、不走系统代理），再对内容判别；
      下载失败返回 kind=unknown，note 说明网络失败。
    - 全程不抛异常；解析失败归入 skip，note 报
      "识别出 X 个节点，跳过 Y 行无法解析"。
    """
    if text is None:
        return DetectResult(kind=_KIND_UNKNOWN, note="输入为空")
    text = str(text).strip()
    if not text:
        return DetectResult(kind=_KIND_UNKNOWN, note="输入为空")

    # a. URL 下载
    if _looks_like_url(text):
        content, error = _download(text)
        if content is None:
            return DetectResult(kind=_KIND_UNKNOWN, note=error)
        result = _detect_content(content)
        if result.kind != _KIND_UNKNOWN:
            result.downloaded_from = text
        return result

    # b-e. 内容判别
    return _detect_content(text)
