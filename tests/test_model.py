"""model.py 测试：指纹稳定性与 mihomo proxies 解析。"""

from nodesift.model import Node, fingerprint_of, node_from_mihomo_proxy


def test_fingerprint_stable():
    """同参数多次计算指纹应完全一致。"""
    a = fingerprint_of("example.com", 443, "vless", "u1", "p1")
    b = fingerprint_of("example.com", 443, "vless", "u1", "p1")
    assert a == b
    assert len(a) == 64  # sha256 hex


def test_fingerprint_differs_by_credentials():
    """不同凭据/端口/协议应得到不同指纹；None 与空串等价。"""
    base = fingerprint_of("example.com", 443, "vless", "u1", "p1")
    diff_user = fingerprint_of("example.com", 443, "vless", "u2", "p1")
    diff_pass = fingerprint_of("example.com", 443, "vless", "u1", "p2")
    diff_port = fingerprint_of("example.com", 8443, "vless", "u1", "p1")
    diff_proto = fingerprint_of("example.com", 443, "trojan", "u1", "p1")
    none_user = fingerprint_of("example.com", 443, "vless", None, None)
    empty_user = fingerprint_of("example.com", 443, "vless", "", "")
    assert len({base, diff_user, diff_pass, diff_port, diff_proto}) == 5
    # None 与空串产生同一指纹（None or "" 归一化）
    assert none_user == empty_user


def test_node_from_mihomo_proxy_vless():
    """解析 vless 节点：基础字段归位，reality-opts 等进 extra。"""
    proxy = {
        "name": "香港-01",
        "type": "vless",
        "server": "hk.example.com",
        "port": 443,
        "username": "23b6b1e1-9e91-4b4a",
        "udp": True,
        "tls": True,
        "flow": "xtls-rprx-vision",
        "reality-opts": {
            "public-key": "Sr4fAji-EXmpHqm0YXKbTK-lydvMA3uW5pfSPWHEtBW",
            "short-id": "0123abcd",
        },
        "client-fingerprint": "chrome",
        "servername": "www.microsoft.com",
    }
    node = node_from_mihomo_proxy(proxy, "sub_daily")
    assert isinstance(node, Node)
    assert node.name == "香港-01"
    assert node.protocol == "vless"
    assert node.server == "hk.example.com"
    assert node.port == 443
    assert node.username == "23b6b1e1-9e91-4b4a"
    assert node.password is None
    assert node.sources == ["sub_daily"]
    # 未知字段全部进 extra
    assert node.extra["reality-opts"]["public-key"].startswith("Sr4fAji")
    assert node.extra["reality-opts"]["short-id"] == "0123abcd"
    assert node.extra["flow"] == "xtls-rprx-vision"
    assert node.extra["tls"] is True
    assert node.extra["udp"] is True
    assert "name" not in node.extra and "server" not in node.extra
    # 指纹与手算一致
    expect = fingerprint_of(
        "hk.example.com", 443, "vless", "23b6b1e1-9e91-4b4a", None
    )
    assert node.fingerprint == expect


def test_node_from_mihomo_proxy_trojan_password():
    """trojan 节点的 password 应进 password 字段。"""
    proxy = {
        "name": "US-02",
        "type": "trojan",
        "server": "us.example.com",
        "port": 443,
        "password": "s3cret-pass",
        "sni": "us.example.com",
    }
    node = node_from_mihomo_proxy(proxy, "sub_b")
    assert node.protocol == "trojan"
    assert node.password == "s3cret-pass"
    assert node.username is None
    assert node.extra == {"sni": "us.example.com"}
    assert node.fingerprint == fingerprint_of(
        "us.example.com", 443, "trojan", None, "s3cret-pass"
    )
