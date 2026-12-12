from datetime import datetime, timedelta

from egress_core.controller import Action, Controller, Limits, State
from egress_core.policy import ProbeResult, Thresholds

T0 = datetime(2026, 12, 12, 12, 0, 0)
LOCS = ["Helsinki", "Frankfurt", "Amsterdam", "Warsaw"]
GOOD = ProbeResult(True, mbps=50, rtt_ms=50, loss_pct=0)
BAD = ProbeResult(True, mbps=5, rtt_ms=50, loss_pct=0)


def make(**kw) -> Controller:
    return Controller(locations=LOCS, current="Helsinki", **kw)


def fail_probes(c: Controller, now: datetime, n: int) -> list:
    out = []
    for i in range(n):
        out.append(c.on_probe(now + timedelta(minutes=5 * i), BAD))
    return out


def test_two_bad_probes_do_not_degrade():
    c = make()
    fail_probes(c, T0, 2)
    assert c.state is State.OK


def test_three_bad_out_of_four_degrades_and_switches():
    c = make()
    decisions = fail_probes(c, T0, 3)
    assert c.state is State.DEGRADED
    assert decisions[-1].action is Action.SWITCH
    assert decisions[-1].target == "Frankfurt"
    assert decisions[-1].reason == "degraded"


def test_switch_success_updates_current_and_state():
    c = make()
    d = fail_probes(c, T0, 3)[-1]
    c.on_switch_result(T0, d.target, ok=True)
    assert c.current == "Frankfurt"
    assert c.state is State.OK


def test_recovery_needs_consecutive_good_probes():
    c = make()
    fail_probes(c, T0, 3)
    c.on_switch_result(T0, "Frankfurt", ok=True)
    c.state = State.DEGRADED  # simulate still degraded before recovery check
    now = T0 + timedelta(minutes=20)
    c.on_probe(now, GOOD)
    c.on_probe(now + timedelta(minutes=5), GOOD)
    assert c.state is State.DEGRADED
    c.on_probe(now + timedelta(minutes=10), GOOD)
    assert c.state is State.OK


def test_cooldown_blocks_second_degraded_switch():
    c = make(limits=Limits(max_per_hour=10))
    d1 = fail_probes(c, T0, 3)[-1]
    c.on_switch_result(T0, d1.target, ok=True)
    # degraded again 10 minutes later, inside the 30 minute cooldown
    decisions = fail_probes(c, T0 + timedelta(minutes=10), 3)
    assert decisions[-1].action is Action.NONE
    assert "cooldown" in decisions[-1].reason


def test_degraded_switch_allowed_after_cooldown():
    c = make(limits=Limits(max_per_hour=10))
    d1 = fail_probes(c, T0, 3)[-1]
    c.on_switch_result(T0, d1.target, ok=True)
    decisions = fail_probes(c, T0 + timedelta(minutes=31), 3)
    assert decisions[-1].action is Action.SWITCH
    assert decisions[-1].target == "Helsinki"


def test_rate_limit_blocks_fourth_switch_within_hour():
    c = make(limits=Limits(max_per_hour=3, cooldown_degraded=timedelta(0)))
    now = T0
    for _ in range(3):
        d = fail_probes(c, now, 3)[-1]
        assert d.action is Action.SWITCH
        c.on_switch_result(now, d.target, ok=True)
        now += timedelta(minutes=5)
    d = fail_probes(c, now, 3)[-1]
    assert d.action is Action.NONE
    assert "rate limit" in d.reason


def test_outage_switches_immediately_even_during_cooldown():
    c = make()
    d1 = fail_probes(c, T0, 3)[-1]
    c.on_switch_result(T0, d1.target, ok=True)
    now = T0 + timedelta(minutes=5)
    assert c.on_liveness(now, alive=False).action is Action.NONE  # first miss
    d = c.on_liveness(now + timedelta(seconds=30), alive=False)   # second miss
    assert d.action is Action.SWITCH
    assert d.reason == "outage"
    assert c.state is State.DOWN


def test_outage_respects_rate_limit_and_blocks_traffic_when_fail_open_off():
    c = make(fail_open=False, limits=Limits(max_per_hour=0))
    c.on_liveness(T0, alive=False)
    d = c.on_liveness(T0 + timedelta(seconds=30), alive=False)
    assert d.action is Action.NONE
    assert c.state is State.DOWN
    assert c.traffic_effect() == "blocked"


def test_outage_with_fail_open_sends_traffic_direct():
    c = make(fail_open=True, limits=Limits(max_per_hour=0))
    c.on_liveness(T0, alive=False)
    c.on_liveness(T0 + timedelta(seconds=30), alive=False)
    assert c.traffic_effect() == "direct"


def test_alive_again_clears_down_state():
    c = make(limits=Limits(max_per_hour=0))
    c.on_liveness(T0, alive=False)
    c.on_liveness(T0, alive=False)
    assert c.state is State.DOWN
    c.on_liveness(T0 + timedelta(minutes=1), alive=True)
    assert c.state is State.OK
    assert c.traffic_effect() == "tunnel"


def test_failed_switch_blacklists_target_and_picks_next():
    c = make(limits=Limits(max_per_hour=10, cooldown_degraded=timedelta(0), failed_retry=timedelta(0)))
    d1 = fail_probes(c, T0, 3)[-1]
    assert d1.target == "Frankfurt"
    c.on_switch_result(T0, "Frankfurt", ok=False)
    d2 = c.on_probe(T0 + timedelta(minutes=15), BAD)
    assert d2.action is Action.SWITCH
    assert d2.target == "Amsterdam"


def test_failed_switch_waits_for_retry_interval():
    c = make(limits=Limits(max_per_hour=10, cooldown_degraded=timedelta(0), failed_retry=timedelta(minutes=15)))
    fail_probes(c, T0, 3)
    c.on_switch_result(T0, "Frankfurt", ok=False)
    d = c.on_probe(T0 + timedelta(minutes=5), BAD)
    assert d.action is Action.NONE
    assert "waiting" in d.reason


def test_no_candidates_means_no_switch():
    c = Controller(locations=["Helsinki"], current="Helsinki")
    c._blacklist["Helsinki"] = T0 + timedelta(hours=1)  # the only location is unusable
    c.on_liveness(T0, alive=False)
    d = c.on_liveness(T0 + timedelta(seconds=30), alive=False)
    assert d.action is Action.NONE
    assert d.reason == "no candidate location available"


def test_switch_result_for_unknown_location_is_rejected():
    c = make()
    try:
        c.on_switch_result(T0, "Warsaw", ok=True)
    except ValueError:
        return
    raise AssertionError("expected ValueError")
