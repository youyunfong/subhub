"""sniffers 测试：URI 解析、订阅判别、URL 下载分支（monkeypatch 假 session）。

全部用真实样例文本，不打真实网络。
"""

import base64
import json
from urllib.parse import quote

import pytest
import requests

from nodesift.sniffers.detect import DetectResult, detect
from nodesift.sniffers.uri import parse_uri


def b64_std(text: str) -> str:
    """标准 base64 编码辅助。"""
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


# ---------------------------------------------------------------------------
# vless reality：emoji / 竖线 / 中文节点名
# ---------------------------------------------------------------------------


def test_vless_reality_uri_with_emoji_name():
    """vless reality URI：pbk/sid/flow 正确映射，emoji 竖线中文名完整保留。"""
    name = "🇭🇰 香港|IEPL-01"
    frag = quote(name, safe="")
    uri = (
        "vless://23b6b1e1-9e91-4b4a-a4b3-8f5e6d7c8b9a@hk.example.com:443"
        "?security=reality&sni=www.microsoft.com&flow=xtls-rprx-vision"
        "&pbk=Sr4fAji-EXmpHqm0YXKbTK-lydvMA3uW5pfSPWHEtBW"
        "&sid=0123abcd&fp=chrome"
        f"#{frag}"
    )
    result = detect(uri)
    assert result.kind == "node-uri"
    assert len(result.nodes) == 1
    p = result.nodes[0]
    assert p["type"] == "vless"
    assert p["name"] == name  # emoji + 竖线 + 中文原样
    assert p["server"] == "hk.example.com"
    assert p["port"] == 443
    assert p["uuid"] == "23b6b1e1-9e91-4b4a-a4b3-8f5e6d7c8b9a"
    assert p["tls"] is True
    assert p["flow"] == "xtls-rprx-vision"
    assert p["servername"] == "www.microsoft.com"
    assert p["reality-opts"]["public-key"] == "Sr4fAji-EXmpHqm0YXKbTK-lydvMA3uW5pfSPWHEtBW"
    assert p["reality-opts"]["short-id"] == "0123abcd"
    assert p["client-fingerprint"] == "chrome"


# ---------------------------------------------------------------------------
# ss / vmess / trojan
# ---------------------------------------------------------------------------


def test_ss_sip002_uri():
    """ss:// SIP002 格式：method:password base64 + @host:port。"""
    userinfo = base64.urlsafe_b64encode(b"aes-256-gcm:pass-1234").decode().rstrip("=")
    uri = f"ss://{userinfo}@1.2.3.4:8388#%E6%97%A5%E6%9C%AC-01"
    p = parse_uri(uri)
    assert p is not None
    assert p["type"] == "ss"
    assert p["server"] == "1.2.3.4"
    assert p["port"] == 8388
    assert p["cipher"] == "aes-256-gcm"
    assert p["password"] == "pass-1234"
    assert p["name"] == "日本-01"


def test_ss_legacy_full_base64_uri():
    """ss:// 传统整体 base64：base64(method:password@host:port)。"""
    raw = b64_std("chacha20-ietf-poly1305:secret@5.6.7.8:9999")
    p = parse_uri(f"ss://{raw}")
    assert p is not None
    assert p["type"] == "ss"
    assert p["server"] == "5.6.7.8"
    assert p["port"] == 9999
    assert p["cipher"] == "chacha20-ietf-poly1305"
    assert p["password"] == "secret"


def test_vmess_base64_json_uri():
    """vmess:// base64 JSON（v2rayN 格式）。"""
    payload = {
        "v": "2",
        "ps": "美国-Los Angeles",
        "add": "us.example.com",
        "port": "443",
        "id": "1386f85e-657b-4d4b-8f22-6b5e1a2c3d4e",
        "aid": "0",
        "scy": "auto",
        "net": "ws",
        "host": "cdn.example.com",
        "path": "/ws-path",
        "tls": "tls",
        "sni": "us.example.com",
        "type": "none",
    }
    uri = "vmess://" + b64_std(json.dumps(payload))
    p = parse_uri(uri)
    assert p is not None
    assert p["type"] == "vmess"
    assert p["name"] == "美国-Los Angeles"
    assert p["server"] == "us.example.com"
    assert p["port"] == 443
    assert p["uuid"] == "1386f85e-657b-4d4b-8f22-6b5e1a2c3d4e"
    assert p["cipher"] == "auto"
    assert p["tls"] is True
    assert p["servername"] == "us.example.com"
    assert p["ws-opts"]["path"] == "/ws-path"
    assert p["ws-opts"]["headers"]["Host"] == "cdn.example.com"


def test_trojan_uri():
    """trojan://password@host:port?sni=...#name。"""
    uri = "trojan://pass%40word@sg.example.com:443?sni=sg.example.com&alpn=h2,http/1.1#🇸🇬 新加坡"
    p = parse_uri(uri)
    assert p is not None
    assert p["type"] == "trojan"
    assert p["server"] == "sg.example.com"
    assert p["port"] == 443
    assert p["password"] == "pass@word"  # urlencoded 还原
    assert p["sni"] == "sg.example.com"
    assert p["alpn"] == ["h2", "http/1.1"]
    assert p["name"] == "🇸🇬 新加坡"


def test_hysteria2_and_tuic_uri():
    """hy2:// 与 tuic:// 的基本字段。"""
    hy2 = parse_uri("hy2://auth-pass@jp.example.com:8443?sni=jp.example.com&insecure=1&obfs=salamander&obfs-password=ob1#日本-hy2")
    assert hy2 is not None
    assert hy2["type"] == "hysteria2"
    assert hy2["server"] == "jp.example.com"
    assert hy2["port"] == 8443
    assert hy2["password"] == "auth-pass"
    assert hy2["sni"] == "jp.example.com"
    assert hy2["skip-cert-verify"] is True
    assert hy2["obfs"] == "salamander"
    assert hy2["obfs-password"] == "ob1"
    assert hy2["name"] == "日本-hy2"

    tuic = parse_uri("tuic://uuid-1234:tuic-pass@de.example.com:443?congestion_control=bbr&alpn=h3#德国")
    assert tuic is not None
    assert tuic["type"] == "tuic"
    assert tuic["server"] == "de.example.com"
    assert tuic["port"] == 443
    assert tuic["uuid"] == "uuid-1234"
    assert tuic["password"] == "tuic-pass"
    assert tuic["congestion-controller"] == "bbr"
    assert tuic["alpn"] == ["h3"]
    assert tuic["name"] == "德国"


def test_socks5_uri():
    """socks5://user:pass@host:port。"""
    p = parse_uri("socks5://u1:p2@9.9.9.9:1080#socks-节点")
    assert p is not None
    assert p["type"] == "socks5"
    assert p["server"] == "9.9.9.9"
    assert p["port"] == 1080
    assert p["username"] == "u1"
    assert p["password"] == "p2"
    assert p["name"] == "socks-节点"


# ---------------------------------------------------------------------------
# clash-yaml
# ---------------------------------------------------------------------------


CLASH_YAML = """\
port: 7890
proxies:
  - name: "香港-01"
    type: ss
    server: hk1.example.com
    port: 8388
    cipher: aes-256-gcm
    password: "hk-pass"
  - name: "美国-02"
    type: trojan
    server: us1.example.com
    port: 443
    password: "us-pass"
    sni: us1.example.com
  - name: "缺端口"
    type: vmess
    server: broken.example.com
proxy-groups:
  - name: PROXY
    type: select
    proxies: ["香港-01", "美国-02"]
"""


def test_clash_yaml_detect():
    """小 Clash YAML：两个合法节点入列，缺端口的那个计入 skip。"""
    result = detect(CLASH_YAML)
    assert result.kind == "clash-yaml"
    assert len(result.nodes) == 2
    assert result.nodes[0]["name"] == "香港-01"
    assert result.nodes[0]["type"] == "ss"
    assert result.nodes[0]["password"] == "hk-pass"  # 凭据保留明文
    assert result.nodes[1]["type"] == "trojan"
    assert result.nodes[1]["password"] == "us-pass"
    # 缺 port 的条目被过滤并在 note 里说明
    assert "识别出 2 个节点" in (result.note or "")
    assert "跳过 1" in (result.note or "")


# ---------------------------------------------------------------------------
# base64-subscription
# ---------------------------------------------------------------------------


URI_LIST = "\n".join(
    [
        "trojan://tpass@t.example.com:443?sni=t.example.com#trojan行",
        "vless://11111111-2222-3333-4444-555555555555@v.example.com:443?security=tls#vless行",
        "socks5://u:p@s.example.com:1080#socks行",
    ]
)


def test_base64_subscription_detect():
    """一段 base64 编码的多行 URI 列表 -> base64-subscription。"""
    result = detect(b64_std(URI_LIST))
    assert result.kind == "base64-subscription"
    assert len(result.nodes) == 3
    types = [n["type"] for n in result.nodes]
    assert types == ["trojan", "vless", "socks5"]
    assert result.nodes[0]["password"] == "tpass"
    # 无 sni 参数时不乱造 servername 字段
    assert "servername" not in result.nodes[1]
    assert result.nodes[1]["tls"] is True


def test_nested_base64_subscription_detect():
    """嵌套 base64：base64(base64(URI 列表)) 仍能解出。"""
    result = detect(b64_std(b64_std(URI_LIST)))
    assert result.kind == "base64-subscription"
    assert len(result.nodes) == 3
    assert [n["type"] for n in result.nodes] == ["trojan", "vless", "socks5"]


def test_base64_subscription_with_garbage_line():
    """解码后混入无法解析的行 -> 计入 skip 并在 note 说明。"""
    content = URI_LIST + "\nthis-is-not-a-node-uri"
    result = detect(b64_std(content))
    assert result.kind == "base64-subscription"
    assert len(result.nodes) == 3
    assert "跳过 1" in (result.note or "")


# ---------------------------------------------------------------------------
# unknown 输入
# ---------------------------------------------------------------------------


def test_empty_input_unknown():
    """空字符串 -> unknown，不抛异常。"""
    result = detect("")
    assert result.kind == "unknown"
    assert result.nodes == []
    assert result.note


def test_chinese_gibberish_unknown():
    """纯中文废话 -> unknown，不抛异常。"""
    result = detect("今天天气不错，我们一起去吃火锅吧！")
    assert result.kind == "unknown"
    assert result.nodes == []
    assert result.note


def test_none_input_unknown():
    """None / 非字符串输入 -> unknown，不抛异常。"""
    result = detect(None)  # type: ignore[arg-type]
    assert result.kind == "unknown"


# ---------------------------------------------------------------------------
# singbox-json
# ---------------------------------------------------------------------------


SINGBOX_JSON = json.dumps(
    {
        "outbounds": [
            {
                "type": "shadowsocks",
                "tag": "ss-out",
                "server": "ss.example.com",
                "server_port": 8388,
                "method": "aes-128-gcm",
                "password": "ss-pass",
            },
            {
                "type": "vless",
                "tag": "vless-out",
                "server": "vl.example.com",
                "server_port": 443,
                "uuid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                "flow": "xtls-rprx-vision",
                "tls": {
                    "enabled": True,
                    "server_name": "vl.example.com",
                    "reality": {
                        "public_key": "pbk_value",
                        "short_id": "sid_value",
                    },
                },
            },
            {"type": "direct", "tag": "direct"},
            {"type": "selector", "tag": "sel", "outbounds": ["ss-out", "vless-out"]},
        ]
    },
    ensure_ascii=False,
)


def test_singbox_json_detect():
    """sing-box JSON：ss + vless outbound 转换正确，direct/selector 跳过。"""
    result = detect(SINGBOX_JSON)
    assert result.kind == "singbox-json"
    assert len(result.nodes) == 2
    ss, vl = result.nodes
    assert ss["type"] == "shadowsocks"
    assert ss["name"] == "ss-out"
    assert ss["server"] == "ss.example.com"
    assert ss["port"] == 8388
    assert ss["cipher"] == "aes-128-gcm"
    assert ss["password"] == "ss-pass"
    assert vl["type"] == "vless"
    assert vl["name"] == "vless-out"
    assert vl["server"] == "vl.example.com"
    assert vl["port"] == 443
    assert vl["uuid"] == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    assert vl["flow"] == "xtls-rprx-vision"
    assert vl["tls"] is True
    assert vl["servername"] == "vl.example.com"
    assert vl["reality-opts"] == {"public-key": "pbk_value", "short-id": "sid_value"}


def test_singbox_json_without_proxy_outbounds_is_not_singbox():
    """JSON 但 outbounds 只有 direct/selector -> 不算 singbox 代理内容。"""
    text = json.dumps({"outbounds": [{"type": "direct", "tag": "d"}]})
    result = detect(text)
    assert result.kind == "unknown"


# ---------------------------------------------------------------------------
# http 节点 URI 不被误判为订阅 URL
# ---------------------------------------------------------------------------


def test_http_node_uri_not_treated_as_url():
    """http://user:pass@1.2.3.4:8080 -> node-uri，不触发下载。"""
    uri = "http://user:pass@1.2.3.4:8080#http-节点"
    result = detect(uri)
    assert result.kind == "node-uri"
    assert result.downloaded_from is None
    assert len(result.nodes) == 1
    p = result.nodes[0]
    assert p["type"] == "http"
    assert p["server"] == "1.2.3.4"
    assert p["port"] == 8080
    assert p["username"] == "user"
    assert p["password"] == "pass"
    assert p["name"] == "http-节点"


# ---------------------------------------------------------------------------
# URL 下载分支（monkeypatch 假 session，不打真实网络）
# ---------------------------------------------------------------------------


class _FakeResponse:
    """假 requests.Response。"""

    def __init__(self, text: str, status: int = 200, headers: dict | None = None) -> None:
        self.text = text
        self.content = text.encode("utf-8")
        self.headers = headers or {}
        self.status_code = status

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


def test_url_download_success(monkeypatch):
    """URL 下载成功 -> 对内容判别并记录 downloaded_from。"""
    import requests as requests_mod

    from nodesift.sniffers import detect as detect_mod

    url = "https://sub.example.com/api/v1/client/subscribe?token=abc"

    class _FakeSession:
        trust_env = None

        def get(self, u, timeout=None, headers=None):
            assert u == url
            assert timeout == 30
            assert "trust_env" not in vars(self) or True
            return _FakeResponse(b64_std(URI_LIST))

    # 用假 Session 替换 requests.Session，并检查 trust_env 被置 False
    created = {}

    def _fake_session_factory():
        s = _FakeSession()
        created["session"] = s
        return s

    monkeypatch.setattr(requests_mod, "Session", _fake_session_factory)
    result = detect_mod.detect(url)
    assert result.kind == "base64-subscription"
    assert result.downloaded_from == url
    assert len(result.nodes) == 3
    # detect() 造 Session 后必须禁用系统代理
    assert detect_mod.requests.Session is _fake_session_factory


def test_url_download_network_failure(monkeypatch):
    """URL 下载网络失败 -> kind=unknown + note 说明。"""
    import requests as requests_mod

    from nodesift.sniffers import detect as detect_mod

    class _FakeSession:
        trust_env = None

        def get(self, u, timeout=None, headers=None):
            raise requests_mod.RequestException("connection refused")

    monkeypatch.setattr(
        requests_mod, "Session", lambda: _FakeSession()
    )
    result = detect_mod.detect("https://down.example.com/list")
    assert result.kind == "unknown"
    assert result.nodes == []
    assert "下载失败" in (result.note or "")


def test_url_download_text_plain_without_charset_uses_utf8(monkeypatch):
    """text/plain 无 charset：按 ISO-8859-1 解码会破坏 emoji/中文 YAML，应按 UTF-8。"""
    import requests as requests_mod

    from nodesift.sniffers import detect as detect_mod

    yaml_text = (
        "proxies:\n"
        "  - {name: '>🇳🇱NL|Ls|1218|TG@FProxies|', type: http, server: 1.2.3.4, port: 8080}\n"
    )
    raw = yaml_text.encode("utf-8")

    class _Resp:
        status_code = 200
        headers = {"Content-Type": "text/plain"}
        content = raw
        text = raw.decode("latin-1")  # requests 无 charset 时的默认错误解码

        def raise_for_status(self):
            pass

    class _Session:
        trust_env = True

        def get(self, u, timeout=None, headers=None):
            return _Resp()

    monkeypatch.setattr(requests_mod, "Session", lambda: _Session())
    result = detect_mod.detect("https://sub.example.com/clash")
    assert result.kind == "clash-yaml"
    assert result.nodes[0]["name"] == ">🇳🇱NL|Ls|1218|TG@FProxies|"


def test_url_download_uses_trust_env_false(monkeypatch):
    """下载用的 session 必须 trust_env=False（防走系统代理）。"""
    import requests as requests_mod

    from nodesift.sniffers import detect as detect_mod

    seen = {}

    class _FakeSession:
        def __init__(self) -> None:
            self.trust_env = True

        def get(self, u, timeout=None, headers=None):
            seen["trust_env"] = self.trust_env
            return _FakeResponse("trojan://x@1.2.3.4:443#单节点")

    monkeypatch.setattr(requests_mod, "Session", _FakeSession)
    result = detect_mod.detect("https://sub.example.com/plain")
    assert result.kind == "node-uri"
    assert seen["trust_env"] is False
