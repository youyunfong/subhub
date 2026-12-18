from nodesift.public_detect import public_signals


def test_public_signals_matches_tg_channel():
    assert public_signals(">🇳🇱NL|Ls|1128|TG@FProxies| 10") == ["TG@"]


def test_public_signals_matches_free_keywords():
    assert public_signals("免费节点-01") == ["免费"]
    assert public_signals("my-free-node") == ["free"]
    assert public_signals("freedom-node") == []


def test_public_signals_none_for_private_name():
    assert public_signals("bucharest-blade4-rack451") == []
    assert public_signals("") == []
