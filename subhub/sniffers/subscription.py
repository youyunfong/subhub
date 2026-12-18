"""订阅格式判别：clash-yaml / singbox-json / base64-subscription 三种
内容形态的独立识别函数，由 detect() 依序调用。

每个函数返回 (nodes, skipped) 或 None（形态不符）。识别失败不抛异常，
skipped 记录无法解析的行数，最终汇入 DetectResult.note。
"""

from __future__ import annotations

import base64
import binascii
import json
import re

import yaml

from .uri import looks_like_node_uri, parse_uri

# clash proxies 条目必填字段
_PROXY_REQUIRED = ("name", "type", "server", "port")

# sing-box 里视为代理协议的 outbound type
_SINGBOX_PROXY_TYPES = {
    "shadowsocks",
    "vmess",
    "vless",
    "trojan",
    "hysteria",
    "hysteria2",
    "tuic",
    "socks",
    "http",
}

# base64 特征（标准或 urlsafe 字母表，无空格，足够长）
_B64_CHARS_RE = re.compile(r"^[A-Za-z0-9+/_-]+={0,2}$")

# 解码后内容至少要"可读"：以已知节点 scheme 开头的行占一定比例
_KNOWN_SCHEMES = (
    "ss://",
    "vmess://",
    "vless://",
    "trojan://",
    "hysteria2://",
    "hy2://",
    "tuic://",
    "socks5://",
)


# ---------------------------------------------------------------------------
# clash-yaml
# ---------------------------------------------------------------------------


def try_clash_yaml(text: str) -> tuple[list[dict], int] | None:
    """文本是含 proxies 列表的 Clash YAML 时返回 (nodes, skipped)。

    proxies 条目过滤：必须同时有 name/type/server/port，缺失者计入 skipped。
    原始字段全部保留（含密码等凭据明文），由上层决定存储方式。
    """
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    if not isinstance(data, dict):
        return None
    proxies = data.get("proxies")
    if not isinstance(proxies, list) or not proxies:
        return None

    nodes: list[dict] = []
    skipped = 0
    for item in proxies:
        if (
            isinstance(item, dict)
            and all(item.get(k) is not None for k in _PROXY_REQUIRED)
        ):
            nodes.append(item)
        else:
            skipped += 1
    return nodes, skipped


# ---------------------------------------------------------------------------
# singbox-json
# ---------------------------------------------------------------------------


def _singbox_outbound_to_proxy(ob: dict) -> dict | None:
    """把 sing-box outbound 转成 mihomo proxies 条目同构 dict。

    只转换 shadowsocks/vmess/vless/trojan/hysteria2；不认识的返回 None
    （detect 层计入 skipped）。
    """
    ob_type = str(ob.get("type", "")).lower()
    if ob_type not in ("shadowsocks", "vmess", "vless", "trojan", "hysteria2"):
        return None
    server = str(ob.get("server", "")).strip()
    port = ob.get("server_port")
    if not server or port is None:
        return None
    try:
        port = int(port)
    except (TypeError, ValueError):
        return None
    tag = str(ob.get("tag", "")).strip()

    proxy: dict = {"type": ob_type, "server": server, "port": port}
    proxy["name"] = tag or f"{ob_type}-{server}:{port}"

    tls = ob.get("tls")
    if isinstance(tls, dict) and tls.get("enabled"):
        proxy["tls"] = True
        sni = tls.get("server_name")
        if sni:
            proxy["servername"] = sni

    if ob_type == "shadowsocks":
        proxy["cipher"] = str(ob.get("method", ""))
        proxy["password"] = str(ob.get("password", ""))
    elif ob_type == "vmess":
        proxy["uuid"] = str(ob.get("uuid", ""))
        alter_id = ob.get("alter_id")
        if alter_id is not None:
            proxy["alterId"] = alter_id
        proxy["cipher"] = str(ob.get("security") or "auto")
    elif ob_type == "vless":
        proxy["uuid"] = str(ob.get("uuid", ""))
        flow = ob.get("flow")
        if flow:
            proxy["flow"] = flow
        if isinstance(tls, dict):
            reality = tls.get("reality")
            if isinstance(reality, dict):
                opts: dict = {}
                pbk = reality.get("public_key")
                if pbk:
                    opts["public-key"] = pbk
                sid = reality.get("short_id")
                if sid:
                    opts["short-id"] = sid
                if opts:
                    proxy["reality-opts"] = opts
    elif ob_type == "trojan":
        proxy["password"] = str(ob.get("password", ""))
    elif ob_type == "hysteria2":
        pwd = ob.get("password")
        if pwd is not None:
            proxy["password"] = str(pwd)

    transport = ob.get("transport")
    if isinstance(transport, dict):
        ttype = str(transport.get("type", "")).lower()
        if ttype == "ws":
            proxy["network"] = "ws"
            opts = {}
            path = transport.get("path")
            if path:
                opts["path"] = path
            headers = transport.get("headers")
            if isinstance(headers, dict) and headers.get("Host"):
                opts["headers"] = {"Host": headers["Host"]}
            if opts:
                proxy["ws-opts"] = opts
        elif ttype == "grpc":
            proxy["network"] = "grpc"
            sn = transport.get("service_name")
            if sn:
                proxy["grpc-opts"] = {"grpc-service-name": sn}

    if ob.get("packet_encoding"):
        proxy["packet-encoding"] = ob["packet_encoding"]
    return proxy


def try_singbox_json(text: str) -> tuple[list[dict], int] | None:
    """文本是 sing-box 配置 JSON（outbounds 含代理条目）时返回 (nodes, skipped)。"""
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    outbounds = data.get("outbounds")
    if not isinstance(outbounds, list):
        return None

    nodes: list[dict] = []
    skipped = 0
    has_proxy = False
    for ob in outbounds:
        if not isinstance(ob, dict):
            continue
        if str(ob.get("type", "")).lower() in _SINGBOX_PROXY_TYPES:
            has_proxy = True
            proxy = _singbox_outbound_to_proxy(ob)
            if proxy is not None:
                nodes.append(proxy)
            else:
                skipped += 1
    if not has_proxy:
        return None
    return nodes, skipped


# ---------------------------------------------------------------------------
# base64-subscription
# ---------------------------------------------------------------------------


def _looks_base64(text: str) -> bool:
    """base64 特征：无空白、字母表合法、长度足够、可解码且解码后基本可读。"""
    stripped = text.strip()
    if len(stripped) < 24 or len(stripped) % 4 == 1:
        return False
    if any(ch.isspace() for ch in stripped):
        return False
    if not _B64_CHARS_RE.match(stripped):
        return False
    decoded = _b64_try_decode(stripped)
    if decoded is None:
        return False
    try:
        text_decoded = decoded.decode("utf-8")
    except UnicodeDecodeError:
        return False
    # 解码后可读性：出现已知节点 URI，或绝大多数为可打印字符
    lines = [ln.strip() for ln in text_decoded.splitlines() if ln.strip()]
    if not lines:
        return False
    uri_hits = sum(1 for ln in lines if ln.lower().startswith(_KNOWN_SCHEMES))
    if uri_hits > 0:
        return True
    printable = sum(1 for ch in text_decoded if ch.isprintable() or ch in "\r\n")
    return printable / len(text_decoded) >= 0.95


def _b64_try_decode(data: str) -> bytes | None:
    """标准或 urlsafe base64 解码（补齐 padding），失败返回 None。"""
    stripped = data.strip()
    pad = "=" * ((4 - len(stripped) % 4) % 4)
    for candidate in (stripped + pad, stripped):
        try:
            return base64.b64decode(candidate.encode("ascii"), validate=False)
        except (binascii.Error, ValueError, UnicodeEncodeError):
            continue
    try:
        return base64.urlsafe_b64decode((stripped + pad).encode("ascii"))
    except (binascii.Error, ValueError, UnicodeEncodeError):
        return None


def try_base64_subscription(
    text: str, max_layers: int = 2
) -> tuple[list[dict], int] | None:
    """文本是 base64 订阅时返回 (nodes, skipped)。

    解码后按行拆分，每行是节点 URI 则逐行交给 parse_uri；解码后内容仍像
    base64 则再解一层（嵌套最多 max_layers 层）。
    """
    if not _looks_base64(text):
        return None
    decoded = _b64_try_decode(text.strip())
    if decoded is None:
        return None
    content = decoded.decode("utf-8")

    for _ in range(max_layers - 1):
        if _looks_base64(content):
            inner = _b64_try_decode(content.strip())
            if inner is None:
                break
            try:
                content = inner.decode("utf-8")
            except UnicodeDecodeError:
                break
        else:
            break

    nodes: list[dict] = []
    skipped = 0
    lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
    for line in lines:
        if looks_like_node_uri(line):
            proxy = parse_uri(line)
            if proxy is not None:
                nodes.append(proxy)
            else:
                skipped += 1
        else:
            skipped += 1
    if not nodes:
        return None
    return nodes, skipped
