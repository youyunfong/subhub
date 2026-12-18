"""节点 URI 解析器：把 ss/vmess/vless/trojan/hysteria2/tuic/socks5/http 等单行
节点 URI 解析为 mihomo proxies 条目同构的 dict。

解析失败一律返回 None，不抛异常——由调用方决定如何汇报跳过。
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from urllib.parse import parse_qs, unquote, urlsplit

# 支持的 URI scheme -> mihomo type
_SCHEME_TO_TYPE = {
    "ss": "ss",
    "vmess": "vmess",
    "vless": "vless",
    "trojan": "trojan",
    "hysteria2": "hysteria2",
    "hy2": "hysteria2",
    "tuic": "tuic",
    "socks5": "socks5",
    "http": "http",
    "https": "http",
}

# 这些 scheme 的 http/https 是"订阅 URL"而非节点；带 user:pass@ 或无 @ 的裸
# host:port 才可能是节点。detect() 已负责区分，这里仍做兜底校验。


def _b64_decode_pad(data: str, urlsafe: bool = True) -> bytes | None:
    """容忍缺省 padding 的 base64 解码，失败返回 None。"""
    data = data.strip().replace("\n", "").replace("\r", "")
    if not data:
        return None
    pad = "=" * ((4 - len(data) % 4) % 4)
    data = data + pad
    try:
        if urlsafe:
            return base64.urlsafe_b64decode(data.encode("ascii"))
        return base64.b64decode(data.encode("ascii"))
    except (binascii.Error, ValueError, UnicodeEncodeError):
        return None


def _qs_first(query: str, key: str) -> str | None:
    """取查询串里 key 的首个值（已 unquote）。"""
    vals = parse_qs(query, keep_blank_values=True).get(key)
    return vals[0] if vals else None


def _to_int(value: str | int | None, default: int = 0) -> int:
    """安全转 int，失败给 default。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _clean_name(name: str | None) -> str:
    """节点名兜底：空名给空串，其余原样保留（emoji/竖线/中文不动）。"""
    return name if isinstance(name, str) else ""


def _split_host_port(netloc: str) -> tuple[str | None, int | None]:
    """把 netloc 拆成 (host, port)；不支持 IPv6 中括号外的裸地址。"""
    if not netloc:
        return None, None
    # IPv6 字面量形式 [::1]:443
    m = re.match(r"^\[(.+)\]:(\d+)$", netloc)
    if m:
        return m.group(1), int(m.group(2))
    m = re.match(r"^(.+):(\d+)$", netloc)
    if m:
        return m.group(1), int(m.group(2))
    return netloc, None


def looks_like_node_uri(line: str) -> bool:
    """判断一行文本是否像节点 URI（scheme 在支持列表内）。"""
    line = line.strip()
    if "://" not in line:
        return False
    scheme = line.split("://", 1)[0].lower()
    if scheme not in _SCHEME_TO_TYPE:
        return False
    # http/https 必须带 host:port 形态才视为节点，否则更像订阅 URL
    if scheme in ("http", "https"):
        rest = line.split("://", 1)[1]
        netloc = rest.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        host, port = _split_host_port(netloc)
        return host is not None and port is not None
    return True


# ---------------------------------------------------------------------------
# 各协议解析
# ---------------------------------------------------------------------------


def _parse_ss(rest: str) -> dict | None:
    """ss:// 解析。

    兼容两种格式：
    - 传统：base64(method:password@host:port) 整体编码
    - SIP002：base64(method:password)@host:port?plugin=...#tag
    """
    # 拆掉 #fragment（节点名，可能 urlencoded）
    if "#" in rest:
        rest, frag = rest.split("#", 1)
        name = unquote(frag)
    else:
        name = ""
    # 拆掉 ?query（插件参数，按任务要求忽略）
    if "?" in rest:
        rest = rest.split("?", 1)[0]

    if "@" in rest:
        # SIP002：userinfo@host:port
        userinfo_b64, hostport = rest.rsplit("@", 1)
        host, port = _split_host_port(hostport)
        if host is None or port is None:
            return None
        raw = _b64_decode_pad(userinfo_b64, urlsafe=True)
        if raw is None:
            # 有些实现直接放明文 method:password
            raw = userinfo_b64.encode("utf-8")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
        if ":" not in text:
            return None
        method, password = text.split(":", 1)
        return {
            "name": _clean_name(name) or f"ss-{host}:{port}",
            "type": "ss",
            "server": host,
            "port": port,
            "cipher": method,
            "password": password,
        }

    # 传统整体 base64：method:password@host:port
    raw = _b64_decode_pad(rest, urlsafe=True)
    if raw is None:
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if ":" not in text or "@" not in text:
        return None
    method_pass, hostport = text.rsplit("@", 1)
    if ":" not in method_pass:
        return None
    method, password = method_pass.split(":", 1)
    host, port = _split_host_port(hostport)
    if host is None or port is None:
        return None
    return {
        "name": _clean_name(name) or f"ss-{host}:{port}",
        "type": "ss",
        "server": host,
        "port": port,
        "cipher": method,
        "password": password,
    }


def _parse_vmess(rest: str) -> dict | None:
    """vmess:// 解析：base64 JSON（v2rayN 格式）。"""
    if "#" in rest:
        rest, frag = rest.split("#", 1)
        frag_name = unquote(frag)
    else:
        frag_name = ""
    raw = _b64_decode_pad(rest, urlsafe=True)
    if raw is None:
        raw = _b64_decode_pad(rest, urlsafe=False)
    if raw is None:
        return None
    try:
        info = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(info, dict):
        return None
    server = str(info.get("add", "")).strip()
    port = _to_int(info.get("port"), 0)
    uuid = str(info.get("id", "")).strip()
    if not server or port <= 0 or not uuid:
        return None

    proxy: dict = {
        "name": _clean_name(str(info.get("ps", ""))) or frag_name or f"vmess-{server}:{port}",
        "type": "vmess",
        "server": server,
        "port": port,
        "uuid": uuid,
        "alterId": _to_int(info.get("aid"), 0),
        "cipher": str(info.get("scy") or "auto"),
    }
    network = str(info.get("net") or "tcp").lower()
    if network and network != "tcp":
        proxy["network"] = network
    tls = str(info.get("tls") or "").lower()
    if tls in ("tls", "true", "1"):
        proxy["tls"] = True
        sni = str(info.get("sni") or "").strip()
        if sni:
            proxy["servername"] = sni
    host = str(info.get("host") or "").strip()
    path = str(info.get("path") or "").strip()
    if network == "ws":
        proxy["ws-opts"] = {}
        if host:
            proxy["ws-opts"]["headers"] = {"Host": host}
        if path:
            proxy["ws-opts"]["path"] = path
    elif network in ("grpc",) and path:
        proxy["grpc-opts"] = {"grpc-service-name": path}
    header_type = str(info.get("type") or "").strip()
    if header_type and header_type != "none":
        # tcp headerObfuscation
        proxy["tcp-opts"] = header_type
    return proxy


def _parse_vless(rest: str) -> dict | None:
    """vless://UUID@host:port?params#name 解析。"""
    if "@" not in rest:
        return None
    userinfo, hostpart = rest.split("@", 1)
    # 拆 query / fragment
    if "#" in hostpart:
        hostpart, frag = hostpart.split("#", 1)
        name = unquote(frag)
    else:
        name = ""
    if "?" in hostpart:
        hostpart, query = hostpart.split("?", 1)
    else:
        query = ""
    host, port = _split_host_port(hostpart)
    if host is None or port is None:
        return None
    uuid = unquote(userinfo)
    if not uuid:
        return None

    proxy: dict = {
        "name": _clean_name(name) or f"vless-{host}:{port}",
        "type": "vless",
        "server": host,
        "port": port,
        "uuid": uuid,
    }
    security = (_qs_first(query, "security") or "").lower()
    if security or (_qs_first(query, "tls") or "").lower() in ("1", "true"):
        proxy["tls"] = True
    flow = _qs_first(query, "flow")
    if flow:
        proxy["flow"] = flow
    sni = _qs_first(query, "sni")
    if sni:
        proxy["servername"] = sni
    fp = _qs_first(query, "fp")
    if fp:
        proxy["client-fingerprint"] = fp
    pbk = _qs_first(query, "pbk")
    sid = _qs_first(query, "sid")
    if pbk:
        reality = {"public-key": pbk}
        if sid:
            reality["short-id"] = sid
        proxy["reality-opts"] = reality
    service_name = _qs_first(query, "serviceName")
    network = (_qs_first(query, "type") or "tcp").lower()
    if network and network != "tcp":
        proxy["network"] = network
    ws_host = _qs_first(query, "host")
    ws_path = _qs_first(query, "path")
    if network == "ws":
        opts: dict = {}
        if ws_path:
            opts["path"] = ws_path
        if ws_host:
            opts["headers"] = {"Host": ws_host}
        if opts:
            proxy["ws-opts"] = opts
    elif network == "grpc":
        if service_name:
            proxy["grpc-opts"] = {"grpc-service-name": service_name}
    alpn = _qs_first(query, "alpn")
    if alpn:
        proxy["alpn"] = [a.strip() for a in alpn.split(",") if a.strip()]
    return proxy


def _parse_trojan(rest: str) -> dict | None:
    """trojan://password@host:port?sni=...#name 解析。"""
    if "@" not in rest:
        return None
    password, hostpart = rest.split("@", 1)
    if "#" in hostpart:
        hostpart, frag = hostpart.split("#", 1)
        name = unquote(frag)
    else:
        name = ""
    if "?" in hostpart:
        hostpart, query = hostpart.split("?", 1)
    else:
        query = ""
    host, port = _split_host_port(hostpart)
    if host is None or port is None:
        return None

    proxy: dict = {
        "name": _clean_name(name) or f"trojan-{host}:{port}",
        "type": "trojan",
        "server": host,
        "port": port,
        "password": unquote(password),
    }
    sni = _qs_first(query, "sni")
    if sni:
        proxy["sni"] = sni
    alpn = _qs_first(query, "alpn")
    if alpn:
        proxy["alpn"] = [a.strip() for a in alpn.split(",") if a.strip()]
    fp = _qs_first(query, "fp")
    if fp:
        proxy["client-fingerprint"] = fp
    network = (_qs_first(query, "type") or "").lower()
    if network and network != "tcp":
        proxy["network"] = network
        if network == "ws":
            ws_path = _qs_first(query, "path")
            ws_host = _qs_first(query, "host")
            opts: dict = {}
            if ws_path:
                opts["path"] = ws_path
            if ws_host:
                opts["headers"] = {"Host": ws_host}
            if opts:
                proxy["ws-opts"] = opts
    return proxy


def _parse_hysteria2(rest: str) -> dict | None:
    """hysteria2:// 或 hy2://：auth@host:port?sni/insecure/obfs#name。"""
    if "@" in rest:
        auth, hostpart = rest.split("@", 1)
    else:
        auth, hostpart = "", rest
    if "#" in hostpart:
        hostpart, frag = hostpart.split("#", 1)
        name = unquote(frag)
    else:
        name = ""
    if "?" in hostpart:
        hostpart, query = hostpart.split("?", 1)
    else:
        query = ""
    host, port = _split_host_port(hostpart)
    if host is None or port is None:
        return None

    proxy: dict = {
        "name": _clean_name(name) or f"hysteria2-{host}:{port}",
        "type": "hysteria2",
        "server": host,
        "port": port,
    }
    if auth:
        proxy["password"] = unquote(auth)
    sni = _qs_first(query, "sni")
    if sni:
        proxy["sni"] = sni
    insecure = (_qs_first(query, "insecure") or "").lower()
    if insecure in ("1", "true"):
        proxy["skip-cert-verify"] = True
    obfs = _qs_first(query, "obfs")
    obfs_password = _qs_first(query, "obfs-password")
    if obfs:
        proxy["obfs"] = obfs
        if obfs_password:
            proxy["obfs-password"] = obfs_password
    alpn = _qs_first(query, "alpn")
    if alpn:
        proxy["alpn"] = [a.strip() for a in alpn.split(",") if a.strip()]
    return proxy


def _parse_tuic(rest: str) -> dict | None:
    """tuic://uuid:password@host:port?congestion_control/alpn#name。"""
    if "@" not in rest:
        return None
    userinfo, hostpart = rest.split("@", 1)
    if "#" in hostpart:
        hostpart, frag = hostpart.split("#", 1)
        name = unquote(frag)
    else:
        name = ""
    if "?" in hostpart:
        hostpart, query = hostpart.split("?", 1)
    else:
        query = ""
    host, port = _split_host_port(hostpart)
    if host is None or port is None:
        return None
    uuid = unquote(userinfo)
    password = None
    if ":" in uuid:
        uuid, password = uuid.split(":", 1)
    if not uuid:
        return None

    proxy: dict = {
        "name": _clean_name(name) or f"tuic-{host}:{port}",
        "type": "tuic",
        "server": host,
        "port": port,
        "uuid": uuid,
    }
    if password is not None:
        proxy["password"] = password
    cc = _qs_first(query, "congestion_control") or _qs_first(query, "congestion-control")
    if cc:
        proxy["congestion-controller"] = cc
    alpn = _qs_first(query, "alpn")
    if alpn:
        proxy["alpn"] = [a.strip() for a in alpn.split(",") if a.strip()]
    sni = _qs_first(query, "sni")
    if sni:
        proxy["sni"] = sni
    udp_relay_mode = _qs_first(query, "udp_relay_mode")
    if udp_relay_mode:
        proxy["udp-relay-mode"] = udp_relay_mode
    return proxy


def _parse_socks_or_http(scheme: str, rest: str) -> dict | None:
    """socks5:// 与 http(s):// 节点：[user:pass@]host:port。"""
    if "#" in rest:
        rest, frag = rest.split("#", 1)
        name = unquote(frag)
    else:
        name = ""
    if "?" in rest:
        rest = rest.split("?", 1)[0]
    if "@" in rest:
        userinfo, hostpart = rest.rsplit("@", 1)
    else:
        userinfo, hostpart = "", rest
    host, port = _split_host_port(hostpart)
    if host is None or port is None:
        return None

    proxy_type = "socks5" if scheme == "socks5" else "http"
    proxy: dict = {
        "name": _clean_name(name) or f"{proxy_type}-{host}:{port}",
        "type": proxy_type,
        "server": host,
        "port": port,
    }
    if userinfo:
        user_pass = unquote(userinfo)
        if ":" in user_pass:
            user, pwd = user_pass.split(":", 1)
            proxy["username"] = user
            proxy["password"] = pwd
        else:
            proxy["username"] = user_pass
    return proxy


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

_PARSERS = {
    "ss": _parse_ss,
    "vmess": _parse_vmess,
    "vless": _parse_vless,
    "trojan": _parse_trojan,
    "hysteria2": _parse_hysteria2,
    "hy2": _parse_hysteria2,
    "tuic": _parse_tuic,
    "socks5": _parse_socks_or_http,
    "http": _parse_socks_or_http,
    "https": _parse_socks_or_http,
}


def parse_uri(line: str) -> dict | None:
    """把一行节点 URI 解析为 mihomo proxies 条目同构 dict；解析不了返回 None。

    支持的 scheme：ss / vmess / vless / trojan / hysteria2 / hy2 / tuic /
    socks5 / http / https。名字含 emoji、竖线、中文时原样保留
    （#fragment 经 urllib.parse.unquote 还原）。
    """
    line = (line or "").strip()
    if "://" not in line:
        return None
    scheme, rest = line.split("://", 1)
    scheme = scheme.lower()
    parser = _PARSERS.get(scheme)
    if parser is None:
        return None
    try:
        if scheme in ("socks5", "http", "https"):
            return parser(scheme, rest)  # type: ignore[call-arg]
        return parser(rest)
    except Exception:  # noqa: BLE001 - 全程不抛异常是模块契约
        return None
