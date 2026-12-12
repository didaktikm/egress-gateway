from egress_core.policy import ProbeResult, Thresholds, is_good


def test_unreachable_is_bad():
    assert not is_good(ProbeResult(reachable=False), Thresholds())


def test_speed_below_minimum_is_bad():
    assert not is_good(ProbeResult(True, mbps=19.9), Thresholds(min_mbps=20))


def test_speed_at_minimum_is_good():
    assert is_good(ProbeResult(True, mbps=20.0), Thresholds(min_mbps=20))


def test_missing_speed_is_bad():
    assert not is_good(ProbeResult(True, mbps=None), Thresholds())


def test_rtt_and_loss_limits():
    t = Thresholds(max_rtt_ms=250, max_loss_pct=5)
    assert not is_good(ProbeResult(True, 50, rtt_ms=251), t)
    assert not is_good(ProbeResult(True, 50, loss_pct=5.1), t)
    assert is_good(ProbeResult(True, 50, rtt_ms=250, loss_pct=5), t)
