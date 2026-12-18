"""sing-box 配置导出器：outbounds JSON，最小可用结构。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from .common import atomic_write_text

if TYPE_CHECKING:
    from ..model import Node


def _tls_block(proxy: dict) -> dict | None:
    """从 proxy 的 tls/reality 字段构造 sing-box tls 块；无 TLS 返回 None。

    hysteria2 基于 QUIC、TLS 恒开，sni 直接映射 server_name
    （解析侧 hy2 URI 不产 tls 标记，只有 sni）。
    """
    reality = proxy.get("reality-opts")
    if isinstance(reality, dict):
        block: dict = {
            "enabled": True,
            "reality": {
                "public_key": str(reality.get("public-key") or ""),
                "short_id": str(reality.get("short-id") or ""),
            },
        }
        fp = proxy.get("client-fingerprint")
        if fp:
            block["utls"] = {"enabled": True, "fingerprint": str(fp)}
        sni = proxy.get("servername")
        if sni:
            block["server_name"] = str(sni)
        return block
    if proxy.get("tls") is True:
        block = {"enabled": True}
        sni = proxy.get("servername") or proxy.get("sni")
        if sni:
            block["server_name"] = str(sni)
        if proxy.get("skip-cert-verify") is True:
            block["insecure"] = True
        alpn = proxy.get("alpn")
        if isinstance(alpn, list) and alpn:
            block["alpn"] = [str(a) for a in alpn]
        return block
    if str(proxy.get("type", "")).lower() == "hysteria2":
        block = {"enabled": True}
        sni = proxy.get("sni") or proxy.get("servername")
        if sni:
            block["server_name"] = str(sni)
        if proxy.get("skip-cert-verify") is True:
            block["insecure"] = True
        return block
    return None


def _transport_block(proxy: dict) -> dict | None:
    """从 proxy 的 network/ws-opts/grpc-opts 构造 sing-box transport 块。"""
    network = str(proxy.get("network") or "tcp").lower()
    if network == "ws":
        block: dict = {"type": "ws"}
        ws_opts = proxy.get("ws-opts")
        if isinstance(ws_opts, dict):
            path = ws_opts.get("path")
            if path:
                block["path"] = str(path)
            host = (ws_opts.get("headers") or {}).get("Host")
            if host:
                block["headers"] = {"Host": str(host)}
        return block
    if network == "grpc":
        block = {"type": "grpc"}
        grpc_opts = proxy.get("grpc-opts")
        if isinstance(grpc_opts, dict):
            sn = grpc_opts.get("grpc-service-name")
            if sn:
                block["service_name"] = str(sn)
        return block
    return None


def _outbound_ss(proxy: dict) -> dict | None:
    cipher = str(proxy.get("cipher") or "")
    if not cipher:
        return None
    return {
        "type": "shadowsocks",
        "method": cipher,
        "password": str(proxy.get("password") or ""),
    }


def _outbound_vmess(proxy: dict) -> dict | None:
    uuid = proxy.get("uuid")
    if not uuid:
        return None
    return {
        "type": "vmess",
        "uuid": str(uuid),
        "alter_id": int(proxy.get("alterId") or 0),
        "security": str(proxy.get("cipher") or "auto"),
    }


def _outbound_vless(proxy: dict) -> dict | None:
    uuid = proxy.get("uuid")
    if not uuid:
        return None
    ob: dict = {"type": "vless", "uuid": str(uuid)}
    flow = proxy.get("flow")
    if flow:
        ob["flow"] = str(flow)
    return ob


def _outbound_trojan(proxy: dict) -> dict | None:
    password = proxy.get("password")
    if password is None:
        return None
    return {"type": "trojan", "password": str(password)}


def _outbound_hysteria2(proxy: dict) -> dict | None:
    ob: dict = {"type": "hysteria2"}
    password = proxy.get("password")
    if password is not None:
        ob["password"] = str(password)
    obfs = proxy.get("obfs")
    if obfs:
        ob["obfs"] = {
            "type": str(obfs),
            "password": str(proxy.get("obfs-password") or ""),
        }
    return ob


_BUILDERS = {
    "ss": _outbound_ss,
    "vmess": _outbound_vmess,
    "vless": _outbound_vless,
    "trojan": _outbound_trojan,
    "hysteria2": _outbound_hysteria2,
}


def proxy_to_outbound(proxy: dict) -> dict | None:
    """mihomo proxy dict -> sing-box outbound；协议不支持或字段缺失返回 None。"""
    protocol = str(proxy.get("type", "")).lower()
    builder = _BUILDERS.get(protocol)
    if builder is None:
        return None
    outbound = builder(proxy)
    if outbound is None:
        return None
    outbound["tag"] = str(proxy.get("name", ""))
    outbound["server"] = str(proxy.get("server") or "")
    outbound["server_port"] = int(proxy.get("port") or 0)
    tls = _tls_block(proxy)
    if tls is not None:
        outbound["tls"] = tls
    transport = _transport_block(proxy)
    if transport is not None:
        outbound["transport"] = transport
    return outbound


def export(nodes: list[Node], path: str) -> tuple[str, int, int]:
    """把节点导出为 sing-box outbounds JSON，返回 (写入路径, exported, skipped)。

    结构最小可用：{"outbounds": [...], "route": {}}；不认识的协议跳过。
    """
    from ..merger import node_to_mihomo_proxy

    outbounds: list[dict] = []
    skipped = 0
    for node in nodes:
        proxy = node_to_mihomo_proxy(node)
        outbound = proxy_to_outbound(proxy)
        if outbound is None:
            skipped += 1
        else:
            outbounds.append(outbound)

    config = {"outbounds": outbounds, "route": {}}
    text = json.dumps(config, ensure_ascii=False, indent=2)
    atomic_write_text(path, text)
    return str(path), len(outbounds), skipped
