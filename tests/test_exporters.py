"""exporters 测试：clash yaml、base64list URI 回环、singbox json。

全部离线：节点手工构造，无网络无子进程。
"""

import base64
import json

import yaml

from nodesift.exporters import clash, singbox
from nodesift.exporters import base64list
from nodesift.exporters.clash import AUTO_GROUP, SELECT_GROUP, region_of
from nodesift.merger import node_to_mihomo_proxy
from nodesift.model import Node, fingerprint_of
from nodesift.sniffers.uri import parse_uri


def make_node(
    name: str,
    server: str = "hk.example.com",
    port: int = 443,
    protocol: str = "vless",
    latency: int | None = 100,
    **extra,
) -> Node:
    return Node(
        name=name,
        protocol=protocol,
        server=server,
        port=port,
        username=None,
        password="pw-1" if protocol in ("ss", "trojan", "hysteria2") else None,
        extra=dict(extra),
        fingerprint=fingerprint_of(server, port, protocol, None, "pw-1" if protocol in ("ss", "trojan", "hysteria2") else None),
        sources=["sub_a"],
        avg_latency_ms=latency,
    )


# -- region_of 纯函数 --------------------------------------------------------


def test_region_of_rules():
    """地区识别规则表逐条验证。"""
    assert region_of("🇷🇴 Bucharest 01") == "🇷🇴 罗马尼亚"
    assert region_of("🇷🇴RO-01") == "🇷🇴 罗马尼亚"
    assert region_of("🇭🇰 HK-IEPL-01") == "🇭🇰 香港"
    assert region_of("HK-01") == "🇭🇰 香港"
    assert region_of("🇹🇼TW-01") == "🇹🇼 台湾"
    assert region_of("🇯🇵JP-01") == "🇯🇵 日本"
    assert region_of("JP-02") == "🇯🇵 日本"
    assert region_of("🇸🇬SG-01") == "🇸🇬 新加坡"
    assert region_of("SG-x") == "🇸🇬 新加坡"
    assert region_of("🇺🇸US-01") == "🇺🇸 美国"
    assert region_of("US-x") == "🇺🇸 美国"
    assert region_of("🇩🇪DE-01") == "🇩🇪 德国"
    assert region_of("NL-x") == "🇳🇱 荷兰"
    assert region_of("🇫🇷FR-01") == "🇫🇷 法国"
    assert region_of("FR-x") == "🇫🇷 法国"
    assert region_of("IT-x") == "🇮🇹 意大利"
    assert region_of("🇧🇷BR-01") == "🇧🇷 巴西"
    assert region_of("mars-relay") == "🌍 其他"
    assert region_of("") == "🌍 其他"


# -- clash --------------------------------------------------------------------


def test_clash_export_yaml_roundtrip(tmp_path):
    """导出后 yaml.safe_load 读回：节点全在、HK 组存在、MATCH 在、注释在头部。"""
    nodes = [
        make_node("🇭🇰 HK-01", server="hk1.example.com", latency=50),
        make_node("🇭🇰 HK-02", server="hk2.example.com", latency=80),
        make_node("JP-01", server="jp.example.com", latency=30),
        make_node("mars-relay", server="mars.example.com", latency=None),
    ]
    path = tmp_path / "out.yaml"
    written = clash.export(nodes, str(path))
    assert written == str(path)

    text = path.read_text(encoding="utf-8")
    # 头注释在文件头
    assert text.startswith("# NodeSift")
    assert "生成时间" in text.split("\n")[1]
    assert "节点数：4" in text

    # 头注释行不是合法 yaml 键，safe_load 靠 # 前缀天然忽略
    data = yaml.safe_load(text)
    names = [p["name"] for p in data["proxies"]]
    assert names == ["JP-01", "🇭🇰 HK-01", "🇭🇰 HK-02", "mars-relay"]  # 延迟升序

    groups = {g["name"]: g for g in data["proxy-groups"]}
    assert SELECT_GROUP in groups
    assert AUTO_GROUP in groups
    assert "🇭🇰 香港" in groups
    assert "🇯🇵 日本" in groups
    assert "🌍 其他" in groups
    # 无 TW/US 节点则无对应组
    assert "🇹🇼 台湾" not in groups
    assert "🇺🇸 美国" not in groups

    hk = groups["🇭🇰 香港"]
    assert hk["type"] == "url-test"
    assert hk["url"] == "http://www.gstatic.com/generate_204"
    assert hk["interval"] == 300
    assert hk["tolerance"] == 50
    assert hk["proxies"] == ["🇭🇰 HK-01", "🇭🇰 HK-02"]

    auto = groups[AUTO_GROUP]
    assert auto["type"] == "url-test"
    assert auto["proxies"] == names  # 全部节点

    select = groups[SELECT_GROUP]
    assert select["type"] == "select"
    assert select["proxies"][0] == AUTO_GROUP
    assert "DIRECT" in select["proxies"]
    assert "🇭🇰 香港" in select["proxies"]

    rules = data["rules"]
    assert rules[0] == "DOMAIN-SUFFIX,local,DIRECT"
    assert rules[1] == "IP-CIDR,127.0.0.0/8,DIRECT,no-resolve"
    assert rules[2] == "GEOIP,CN,DIRECT"
    assert rules[-1] == f"MATCH,{SELECT_GROUP}"


def test_clash_latency_sorting_none_last(tmp_path):
    """avg_latency_ms 升序、None 排最后。"""
    nodes = [
        make_node("slow", server="s.com", latency=500),
        make_node("untested", server="u.com", latency=None),
        make_node("fast", server="f.com", latency=10),
    ]
    path = tmp_path / "out.yaml"
    clash.export(nodes, str(path))
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert [p["name"] for p in data["proxies"]] == ["fast", "slow", "untested"]


def test_clash_emoji_pipe_name_roundtrip(tmp_path):
    """含 emoji 与竖线的节点名往返无损。"""
    name = "🇭🇰 HK-03 | IEPL × 1.5"
    nodes = [make_node(name, server="hk3.example.com")]
    path = tmp_path / "out.yaml"
    clash.export(nodes, str(path))
    text = path.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    assert data["proxies"][0]["name"] == name
    assert data["proxy-groups"][1]["proxies"] == [name]
    assert name in text


# -- base64list ---------------------------------------------------------------


def decode_subscription(path) -> list[str]:
    """读 base64 订阅文件并解码出行。"""
    raw = path.read_text(encoding="utf-8").strip()
    return base64.b64decode(raw).decode("utf-8").splitlines()


def test_base64list_ss_roundtrip(tmp_path):
    """ss 节点 URI 回环：导出再 parse_uri，server/port/密码一致。"""
    nodes = [
        Node(
            name="ss-🇭🇰 | hk-01",
            protocol="ss",
            server="ss.example.com",
            port=8388,
            username=None,
            password="ss-pass-1",
            extra={"cipher": "aes-256-gcm"},
            fingerprint=fingerprint_of("ss.example.com", 8388, "ss", None, "ss-pass-1"),
            sources=["s"],
        )
    ]
    path = tmp_path / "sub.txt"
    out_path, exported, skipped = base64list.export(nodes, str(path))
    assert out_path == str(path)
    assert exported == 1
    assert skipped == 0

    lines = decode_subscription(path)
    assert len(lines) == 1
    proxy = parse_uri(lines[0])
    assert proxy is not None
    assert proxy["type"] == "ss"
    assert proxy["server"] == "ss.example.com"
    assert proxy["port"] == 8388
    assert proxy["cipher"] == "aes-256-gcm"
    assert proxy["password"] == "ss-pass-1"
    assert proxy["name"] == "ss-🇭🇰 | hk-01"


def test_base64list_vless_reality_roundtrip(tmp_path):
    """vless+reality 节点 URI 回环：pbk/sid 回填、名字含竖线无损。"""
    nodes = [
        Node(
            name="vless-🇯🇵 | jp-01",
            protocol="vless",
            server="jp.example.com",
            port=443,
            username=None,
            password=None,
            extra={
                "uuid": "uuid-vless-1",
                "tls": True,
                "servername": "sni.example.com",
                "reality-opts": {"public-key": "pbk-xyz", "short-id": "sid-09"},
                "client-fingerprint": "chrome",
                "flow": "xtls-rprx-vision",
            },
            fingerprint=fingerprint_of("jp.example.com", 443, "vless", None, None),
            sources=["s"],
        )
    ]
    path = tmp_path / "sub.txt"
    _, exported, skipped = base64list.export(nodes, str(path))
    assert exported == 1
    assert skipped == 0

    lines = decode_subscription(path)
    proxy = parse_uri(lines[0])
    assert proxy is not None
    assert proxy["type"] == "vless"
    assert proxy["server"] == "jp.example.com"
    assert proxy["port"] == 443
    assert proxy["uuid"] == "uuid-vless-1"
    assert proxy["tls"] is True
    assert proxy["servername"] == "sni.example.com"
    assert proxy["reality-opts"] == {"public-key": "pbk-xyz", "short-id": "sid-09"}
    assert proxy["client-fingerprint"] == "chrome"
    assert proxy["flow"] == "xtls-rprx-vision"
    assert proxy["name"] == "vless-🇯🇵 | jp-01"


def test_base64list_skips_unknown_protocol(tmp_path):
    """不认识的协议跳过并计入统计。"""
    nodes = [
        make_node("ss-ok", server="a.com", protocol="ss", latency=None, cipher="aes-128-gcm"),
        Node(
            name="tuic-node",
            protocol="tuic",
            server="tuic.example.com",
            port=443,
            username=None,
            password=None,
            extra={"uuid": "u1"},
            fingerprint=fingerprint_of("tuic.example.com", 443, "tuic", None, None),
            sources=["s"],
        ),
    ]
    path = tmp_path / "sub.txt"
    _, exported, skipped = base64list.export(nodes, str(path))
    assert exported == 1
    assert skipped == 1
    lines = decode_subscription(path)
    assert len(lines) == 1
    assert lines[0].startswith("ss://")


def test_base64list_vmess_roundtrip(tmp_path):
    """vmess 组 base64 JSON 回环。"""
    nodes = [
        Node(
            name="vmess-01",
            protocol="vmess",
            server="vm.example.com",
            port=443,
            username=None,
            password=None,
            extra={"uuid": "uuid-vmess", "alterId": 0, "cipher": "auto"},
            fingerprint=fingerprint_of("vm.example.com", 443, "vmess", None, None),
            sources=["s"],
        )
    ]
    path = tmp_path / "sub.txt"
    base64list.export(nodes, str(path))
    proxy = parse_uri(decode_subscription(path)[0])
    assert proxy is not None
    assert proxy["type"] == "vmess"
    assert proxy["server"] == "vm.example.com"
    assert proxy["port"] == 443
    assert proxy["uuid"] == "uuid-vmess"
    assert proxy["name"] == "vmess-01"


# -- singbox ------------------------------------------------------------------


def test_singbox_export_json_valid(tmp_path):
    """json.loads 成功，outbound 数量与节点一致，结构最小可用。"""
    nodes = [
        make_node("ss-01", server="a.com", port=8388, protocol="ss", latency=None, cipher="aes-256-gcm"),
        make_node("vless-01", server="b.com", protocol="vless", latency=None,
                  uuid="u-1", tls=True, servername="sni.example.com",
                  **{"reality-opts": {"public-key": "pbk-1", "short-id": "s1"}}),
        make_node("hy2-01", server="c.com", protocol="hysteria2", latency=None, sni="hy.example.com"),
        Node(
            name="tuic-01",
            protocol="tuic",
            server="tuic.example.com",
            port=443,
            username=None,
            password=None,
            extra={"uuid": "t1"},
            fingerprint=fingerprint_of("tuic.example.com", 443, "tuic", None, None),
            sources=["s"],
        ),
    ]
    path = tmp_path / "out.json"
    out_path, exported, skipped = singbox.export(nodes, str(path))
    assert out_path == str(path)
    assert exported == 3
    assert skipped == 1  # tuic 不支持

    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["route"] == {}
    outbounds = data["outbounds"]
    assert len(outbounds) == 3

    by_tag = {ob["tag"]: ob for ob in outbounds}
    assert by_tag["ss-01"]["type"] == "shadowsocks"
    assert by_tag["ss-01"]["method"] == "aes-256-gcm"
    assert by_tag["ss-01"]["server_port"] == 8388

    vless = by_tag["vless-01"]
    assert vless["type"] == "vless"
    assert vless["tls"]["reality"] == {"public_key": "pbk-1", "short_id": "s1"}
    assert vless["tls"]["server_name"] == "sni.example.com"

    hy2 = by_tag["hy2-01"]
    assert hy2["type"] == "hysteria2"
    assert hy2["tls"]["server_name"] == "hy.example.com"


def test_singbox_export_empty(tmp_path):
    """空节点列表也能导出合法 json。"""
    path = tmp_path / "empty.json"
    _, exported, skipped = singbox.export([], str(path))
    assert exported == 0
    assert skipped == 0
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data == {"outbounds": [], "route": {}}
