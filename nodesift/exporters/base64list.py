"""base64 节点列表导出器：节点 URI 逐行拼包后 base64 编码。"""

from __future__ import annotations

import base64
import json
from typing import TYPE_CHECKING
from urllib.parse import quote

from .common import atomic_write_text

if TYPE_CHECKING:
    from ..model import Node

# 支持导出为 URI 的 mihomo type
_EXPORTABLE = {"ss", "vmess", "vless", "trojan", "hysteria2"}


def _quote_name(name: str) -> str:
    """节点名做 fragment 编码：unsafe 字符（含竖线/空格/中文/emoji）转义。"""
    return quote(name, safe="")


def _uri_ss(proxy: dict) -> str | None:
    """ss -> SIP002：base64(method:password)@host:port#name。"""
    cipher = str(proxy.get("cipher") or "")
    password = proxy.get("password")
    if not cipher or password is None:
        return None
    userinfo = base64.urlsafe_b64encode(f"{cipher}:{password}".encode("utf-8")).decode(
        "ascii"
    )
    return (
        f"ss://{userinfo}@{proxy.get('server')}:{proxy.get('port')}"
        f"#{_quote_name(str(proxy.get('name', '')))}"
    )


def _uri_vmess(proxy: dict) -> str | None:
    """vmess -> v2rayN base64 JSON。"""
    uuid = proxy.get("uuid")
    if not uuid:
        return None
    info: dict = {
        "v": "2",
        "ps": str(proxy.get("name", "")),
        "add": str(proxy.get("server", "")),
        "port": proxy.get("port"),
        "id": str(uuid),
        "aid": proxy.get("alterId", 0),
        "scy": proxy.get("cipher") or "auto",
        "net": proxy.get("network") or "tcp",
    }
    tls_flag = proxy.get("tls")
    if tls_flag is True or tls_flag == "tls":
        info["tls"] = "tls"
    if proxy.get("servername"):
        info["sni"] = str(proxy["servername"])
    ws_opts = proxy.get("ws-opts")
    if isinstance(ws_opts, dict):
        headers = ws_opts.get("headers") or {}
        info["host"] = str(headers.get("Host", ""))
        info["path"] = str(ws_opts.get("path", ""))
    grpc_opts = proxy.get("grpc-opts")
    if isinstance(grpc_opts, dict):
        info["path"] = str(grpc_opts.get("grpc-service-name", ""))
    raw = base64.urlsafe_b64encode(
        json.dumps(info, ensure_ascii=False).encode("utf-8")
    ).decode("ascii")
    return f"vmess://{raw}"


def _uri_vless(proxy: dict) -> str | None:
    """vless -> vless://uuid@host:port?params#name（reality 回填 pbk/sid）。"""
    uuid = proxy.get("uuid")
    if not uuid:
        return None
    params: list[str] = []
    network = str(proxy.get("network") or "tcp").lower()
    reality = proxy.get("reality-opts")
    if isinstance(reality, dict):
        params.append("security=reality")
        pbk = reality.get("public-key")
        if pbk:
            params.append(f"pbk={quote(str(pbk), safe='')}")
        sid = reality.get("short-id")
        if sid:
            params.append(f"sid={quote(str(sid), safe='')}")
        fp = proxy.get("client-fingerprint")
        if fp:
            params.append("fp=" + quote(str(fp), safe=""))
        sni = proxy.get("servername")
        if sni:
            params.append("sni=" + quote(str(sni), safe=""))
        flow = proxy.get("flow")
        if flow:
            params.append("flow=" + quote(str(flow), safe=""))
    else:
        if proxy.get("tls") is True:
            params.append("security=tls")
        sni = proxy.get("servername")
        if sni:
            params.append("sni=" + quote(str(sni), safe=""))
    if network != "tcp":
        params.append("type=" + network)
        ws_opts = proxy.get("ws-opts")
        if network == "ws" and isinstance(ws_opts, dict):
            path = ws_opts.get("path")
            if path:
                params.append("path=" + quote(str(path), safe=""))
            host = (ws_opts.get("headers") or {}).get("Host")
            if host:
                params.append("host=" + quote(str(host), safe=""))
        grpc_opts = proxy.get("grpc-opts")
        if network == "grpc" and isinstance(grpc_opts, dict):
            sn = grpc_opts.get("grpc-service-name")
            if sn:
                params.append("serviceName=" + quote(str(sn), safe=""))
    query = "&".join(params)
    fragment = _quote_name(str(proxy.get("name", "")))
    return (
        f"vless://{uuid}@{proxy.get('server')}:{proxy.get('port')}"
        f"{'?' + query if query else ''}#{fragment}"
    )


def _uri_trojan(proxy: dict) -> str | None:
    """trojan -> trojan://password@host:port?sni#name。"""
    password = proxy.get("password")
    if password is None:
        return None
    params: list[str] = []
    sni = proxy.get("sni") or proxy.get("servername")
    if sni:
        params.append("sni=" + quote(str(sni), safe=""))
    query = "&".join(params)
    return (
        f"trojan://{quote(str(password), safe='')}@{proxy.get('server')}"
        f":{proxy.get('port')}{'?' + query if query else ''}"
        f"#{_quote_name(str(proxy.get('name', '')))}"
    )


def _uri_hysteria2(proxy: dict) -> str | None:
    """hysteria2 -> hysteria2://password@host:port?sni/insecure/obfs#name。"""
    params: list[str] = []
    sni = proxy.get("sni")
    if sni:
        params.append("sni=" + quote(str(sni), safe=""))
    if proxy.get("skip-cert-verify") is True:
        params.append("insecure=1")
    obfs = proxy.get("obfs")
    if obfs:
        params.append("obfs=" + quote(str(obfs), safe=""))
        obfs_password = proxy.get("obfs-password")
        if obfs_password:
            params.append("obfs-password=" + quote(str(obfs_password), safe=""))
    query = "&".join(params)
    auth = quote(str(proxy.get("password") or ""), safe="")
    return (
        f"hysteria2://{auth}@{proxy.get('server')}:{proxy.get('port')}"
        f"{'?' + query if query else ''}#{_quote_name(str(proxy.get('name', '')))}"
    )


_BUILDERS = {
    "ss": _uri_ss,
    "vmess": _uri_vmess,
    "vless": _uri_vless,
    "trojan": _uri_trojan,
    "hysteria2": _uri_hysteria2,
}


def proxy_to_uri(proxy: dict) -> str | None:
    """mihomo proxy dict -> 节点 URI；协议不支持或字段缺失返回 None。"""
    builder = _BUILDERS.get(str(proxy.get("type", "")).lower())
    if builder is None:
        return None
    return builder(proxy)


def export(nodes: list[Node], path: str) -> tuple[str, int, int]:
    """把节点导出为 base64 订阅（URI 逐行 join 后整包编码）。

    返回 (写入路径, exported, skipped)：不认识的协议跳过并计数。
    """
    from ..merger import node_to_mihomo_proxy

    lines: list[str] = []
    skipped = 0
    for node in nodes:
        proxy = node_to_mihomo_proxy(node)
        uri = proxy_to_uri(proxy)
        if uri is None:
            skipped += 1
        else:
            lines.append(uri)

    payload = "\n".join(lines)
    encoded = base64.b64encode(payload.encode("utf-8")).decode("ascii")
    atomic_write_text(path, encoded)
    return str(path), len(lines), skipped
