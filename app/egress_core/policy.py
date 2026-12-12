"""Probe evaluation: decides whether one measurement is good enough.

Pure logic, no I/O, so it is covered by unit tests without a tunnel.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Thresholds:
    min_mbps: float = 20.0
    max_rtt_ms: float = 250.0
    max_loss_pct: float = 5.0
    degrade_bad: int = 3     # bad probes ...
    degrade_of: int = 4      # ... out of the last N
    recover_good: int = 3    # consecutive good probes to leave the degraded state


@dataclass(frozen=True)
class ProbeResult:
    reachable: bool
    mbps: float | None = None
    rtt_ms: float | None = None
    loss_pct: float | None = None


def is_good(probe: ProbeResult, t: Thresholds) -> bool:
    """A probe is good only if the target answered and every measured value is in range."""
    if not probe.reachable:
        return False
    if probe.mbps is None or probe.mbps < t.min_mbps:
        return False
    if probe.rtt_ms is not None and probe.rtt_ms > t.max_rtt_ms:
        return False
    if probe.loss_pct is not None and probe.loss_pct > t.max_loss_pct:
        return False
    return True
