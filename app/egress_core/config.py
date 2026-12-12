"""Loading and validating supervisor.yaml."""
from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

_DURATION = re.compile(r"^\s*(\d+)\s*([smhd]?)\s*$")


def parse_duration(v: str | int | float) -> int:
    """'30s', '15m', '6h', '1d' or a bare number of seconds -> seconds."""
    if isinstance(v, (int, float)):
        return int(v)
    m = _DURATION.match(str(v))
    if not m:
        raise ValueError(f"bad duration: {v!r}")
    return int(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]


class Failover(BaseModel):
    fail_open: bool = True


class Thresholds(BaseModel):
    min_mbps: int = 20
    max_rtt_ms: int = 250
    max_loss_pct: int = 5
    degrade_bad: int = 3
    degrade_of: int = 4
    recover_good: int = 3


class Switching(BaseModel):
    cooldown_degraded_s: int = 1800
    max_per_hour: int = 3
    blacklist_ttl_s: int = 6 * 3600
    failed_retry_s: int = 900


class Commands(BaseModel):
    """External commands the supervisor runs. Lists of argv; {location} is substituted."""
    dnsmasq_test: list[str] = ["dnsmasq", "--test"]
    dnsmasq_restart: list[str] = ["systemctl", "restart", "dnsmasq"]
    tunnel_connect: list[str] = ["adguardvpn-cli", "connect", "-l", "{location}"]
    tunnel_disconnect: list[str] = ["adguardvpn-cli", "disconnect"]


class CoreConfig(BaseModel):
    state_dir: Path
    socket: Path
    fail_open_file: Path
    direct_domains: Path
    failover: Failover = Field(default_factory=Failover)
    locations: list[str] = Field(default_factory=list)
    thresholds: Thresholds = Field(default_factory=Thresholds)
    switching: Switching = Field(default_factory=Switching)
    liveness_fail_threshold: int = 2
    pin_max_hours: int = 24
    direct_upstream: str = ""
    commands: Commands = Field(default_factory=Commands)

    @property
    def database(self) -> Path:
        return self.state_dir / "egress.db"


def load_config(path: Path) -> CoreConfig:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    paths = raw.get("paths", {})
    th = raw.get("thresholds", {}) or {}
    window = th.get("degrade_window", {}) or {}
    sw = raw.get("switching", {}) or {}
    kw: dict = {}
    if th:
        kw["thresholds"] = Thresholds(
            **{k: th[k] for k in ("min_mbps", "max_rtt_ms", "max_loss_pct", "recover_good") if k in th},
            **({"degrade_bad": window["bad"]} if "bad" in window else {}),
            **({"degrade_of": window["of"]} if "of" in window else {}),
        )
    if sw:
        kw["switching"] = Switching(**{
            name: parse_duration(sw[key]) if name.endswith("_s") else int(sw[key])
            for name, key in (("cooldown_degraded_s", "cooldown_degraded"), ("max_per_hour", "max_per_hour"),
                              ("blacklist_ttl_s", "blacklist_ttl"), ("failed_retry_s", "failed_retry"))
            if key in sw
        })
    if "pin" in raw and "max_duration" in (raw["pin"] or {}):
        kw["pin_max_hours"] = parse_duration(raw["pin"]["max_duration"]) // 3600
    if "liveness" in raw and "fail_threshold" in (raw["liveness"] or {}):
        kw["liveness_fail_threshold"] = int(raw["liveness"]["fail_threshold"])
    if "commands" in raw:
        kw["commands"] = Commands(**raw["commands"])
    return CoreConfig(
        state_dir=paths["state_dir"],
        socket=paths["socket"],
        fail_open_file=paths["fail_open_file"],
        direct_domains=paths["direct_domains"],
        failover=Failover(**raw.get("failover", {})),
        locations=list((raw.get("locations") or {}).get("preferred", [])),
        direct_upstream=str((raw.get("dns") or {}).get("direct_upstream", "")),
        **kw,
    )
