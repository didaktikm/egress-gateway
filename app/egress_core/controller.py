"""Failover state machine.

The controller takes measurements and liveness signals and returns decisions.
It does not touch the tunnel itself: the caller performs the switch and reports
the result back through on_switch_result().
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum

from egress_core.policy import ProbeResult, Thresholds, is_good


class State(str, Enum):
    OK = "ok"
    DEGRADED = "degraded"
    DOWN = "down"


class Action(str, Enum):
    NONE = "none"
    SWITCH = "switch"


@dataclass(frozen=True)
class Decision:
    action: Action
    target: str | None = None
    reason: str = ""


@dataclass(frozen=True)
class Limits:
    liveness_fail_threshold: int = 2
    cooldown_degraded: timedelta = timedelta(minutes=30)
    max_per_hour: int = 3
    blacklist_ttl: timedelta = timedelta(hours=6)
    failed_retry: timedelta = timedelta(minutes=15)


@dataclass
class Controller:
    locations: list[str]
    current: str
    thresholds: Thresholds = field(default_factory=Thresholds)
    limits: Limits = field(default_factory=Limits)
    fail_open: bool = True

    state: State = State.OK
    _window: deque = field(init=False)
    _good_streak: int = 0
    _down_streak: int = 0
    _last_degraded_switch: datetime | None = None
    _switches: deque = field(default_factory=deque)
    _blacklist: dict[str, datetime] = field(default_factory=dict)
    _retry_after: datetime | None = None
    _pending: str | None = None
    _pending_degraded: bool = False

    def __post_init__(self) -> None:
        self._window = deque(maxlen=self.thresholds.degrade_of)

    # ---- inputs ----

    def on_liveness(self, now: datetime, alive: bool) -> Decision:
        if alive:
            self._down_streak = 0
            if self.state is State.DOWN:
                self.state = State.OK
            return Decision(Action.NONE)
        self._down_streak += 1
        if self._down_streak < self.limits.liveness_fail_threshold:
            return Decision(Action.NONE)
        self.state = State.DOWN
        return self._try_switch(now, reason="outage", degraded=False)

    def on_probe(self, now: datetime, probe: ProbeResult) -> Decision:
        if self.state is State.DOWN:
            return Decision(Action.NONE)  # outage handling owns the decision
        good = is_good(probe, self.thresholds)
        self._window.append(not good)
        self._good_streak = self._good_streak + 1 if good else 0

        bad = sum(self._window)
        if self.state is State.DEGRADED and self._good_streak >= self.thresholds.recover_good:
            self.state = State.OK
            self._window.clear()
            return Decision(Action.NONE, reason="recovered")

        if bad >= self.thresholds.degrade_bad:
            self.state = State.DEGRADED
            return self._try_switch(now, reason="degraded", degraded=True)
        return Decision(Action.NONE)

    def on_switch_result(self, now: datetime, location: str, ok: bool) -> None:
        if self._pending != location:
            raise ValueError(f"unexpected result for {location!r}, pending is {self._pending!r}")
        degraded = self._pending_degraded
        self._pending = None
        self._pending_degraded = False
        if ok:
            self.current = location
            self.state = State.OK
            self._window.clear()
            self._good_streak = 0
            self._down_streak = 0
            if degraded:
                # cooldown counts from a switch that actually happened, not from an attempt
                self._last_degraded_switch = now
        else:
            self._blacklist[location] = now + self.limits.blacklist_ttl
            self._retry_after = now + self.limits.failed_retry
            # state stays as it was; the next probe or liveness signal decides again

    # ---- outputs ----

    def traffic_effect(self) -> str:
        """What happens to foreign traffic right now: through the tunnel, direct, or blocked."""
        if self.state is State.DOWN:
            return "direct" if self.fail_open else "blocked"
        return "tunnel"

    # ---- internals ----

    def _try_switch(self, now: datetime, reason: str, degraded: bool) -> Decision:
        if self._pending is not None:
            return Decision(Action.NONE, reason="switch already in progress")
        if self._retry_after is not None and now < self._retry_after:
            return Decision(Action.NONE, reason="waiting after failed switch")
        self._prune_switches(now)
        if len(self._switches) >= self.limits.max_per_hour:
            return Decision(Action.NONE, reason="rate limit: max switches per hour reached")
        if degraded and self._last_degraded_switch is not None:
            if now - self._last_degraded_switch < self.limits.cooldown_degraded:
                return Decision(Action.NONE, reason="cooldown after degraded switch")

        target = self._next_candidate(now, reason)
        if target is None:
            return Decision(Action.NONE, reason="no candidate location available")

        self._pending = target
        self._pending_degraded = degraded
        self._switches.append(now)  # failed attempts count toward the hourly limit too
        return Decision(Action.SWITCH, target=target, reason=reason)

    def _next_candidate(self, now: datetime, reason: str) -> str | None:
        available = [
            loc for loc in self.locations
            if loc != self.current and self._blacklist.get(loc, now) <= now
        ]
        if available:
            return available[0]
        # During an outage the current location is a reconnect candidate of last resort.
        if reason == "outage" and self._blacklist.get(self.current, now) <= now:
            return self.current
        return None

    def _prune_switches(self, now: datetime) -> None:
        while self._switches and now - self._switches[0] >= timedelta(hours=1):
            self._switches.popleft()
