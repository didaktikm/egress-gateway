"""Wire format of the gateway state and the IPC methods that act on it.

to_wire()/apply_wire() turn a GatewayState into the JSON snapshot that "state.get"
returns and back. state_handler() serves every method of docs/ui-ipc.md on top of a
GatewayState; the supervisor serves its own state with it, and the UI's mock
supervisor serves the demo state.
"""
from __future__ import annotations

import dataclasses
from datetime import datetime
from typing import Any, Callable

from egress_core import ipc
from egress_core.state import (
    ActionError, AuditEntry, ClientDomain, Domain, Event, GatewayState, Location, Pin, Report, SettingsVersion,
)

PROTOCOL_VERSION = 1


# ---------------------------------------------------------------- snapshot codec

# Attribute -> how to decode it. Everything else in the snapshot is plain JSON.
_DT = "datetime"
_LISTS = {
    "locations": Location, "events": Event, "domains": Domain, "reports": Report,
    "settings_versions": SettingsVersion, "audit": AuditEntry,
}
_FIELDS = [
    "gateway_ip", "current", "switch_from", "switch_at", "pin_max_hours", "pin", "locations_refreshed",
    "last_probe", "uptime_30d", "routing", "rates", "locations", "events", "domains", "domains_version",
    "domains_applied", "reports", "settings_versions", "audit", "xray_nodes", "vless", "infra",
]
_DATETIMES = {"switch_at", "locations_refreshed", "domains_applied"}


def _enc(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.isoformat()
    if dataclasses.is_dataclass(v):
        return {f.name: _enc(getattr(v, f.name)) for f in dataclasses.fields(v)}
    if isinstance(v, dict):
        return {k: _enc(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_enc(x) for x in v]
    return v


def _dt(v: str | None) -> datetime | None:
    return datetime.fromisoformat(v) if v else None


def _dec_obj(cls: type, raw: dict) -> Any:
    kw = {}
    for f in dataclasses.fields(cls):
        if f.name not in raw:
            continue
        v = raw[f.name]
        if f.type in ("datetime", "datetime | None"):
            v = _dt(v)
        elif cls is Report and f.name == "domains":
            v = [ClientDomain(**d) for d in v]
        kw[f.name] = v
    return cls(**kw)


def to_wire(store: GatewayState) -> dict:
    snap = {name: _enc(getattr(store, name)) for name in _FIELDS}
    snap["last_probe"] = _enc(store.last_probe)
    snap["protocol"] = PROTOCOL_VERSION
    return snap


def apply_wire(store: GatewayState, snap: dict) -> None:
    for name in _FIELDS:
        if name not in snap:
            continue
        v = snap[name]
        if name in _LISTS:
            v = [_dec_obj(_LISTS[name], x) for x in v]
        elif name == "pin":
            v = _dec_obj(Pin, v) if v else None
        elif name in _DATETIMES:
            v = _dt(v)
        elif name == "last_probe":
            v = dict(v, ts=_dt(v.get("ts")))
        elif name == "vless":
            v = dict(v, applied=_dt(v.get("applied"))) if v else {}
        elif name in ("routing", "rates"):
            v = [tuple(x) for x in v]
        elif name == "infra":
            v = dict(v, plan=[tuple(x) for x in v.get("plan", [])], jobs=[tuple(x) for x in v.get("jobs", [])],
                     access=[tuple(x) for x in v.get("access", [])])
        setattr(store, name, v)


# ---------------------------------------------------------------- methods

# method -> (Store method, parameter names in call order, takes actor first)
METHODS: dict[str, tuple[str, tuple[str, ...], bool]] = {
    "tunnel.restart": ("restart_client", (), True),
    "location.connect": ("connect", ("location", "reason"), True),
    "location.pin": ("set_pin", ("location", "hours", "reason"), True),
    "location.unpin": ("clear_pin", (), True),
    "location.unblacklist": ("unblacklist", ("location",), True),
    "locations.refresh": ("refresh_locations", (), True),
    "domains.preview": ("preview_domain", ("domain",), False),
    "domains.add": ("add_domain", ("domain", "comment"), True),
    "domains.toggle": ("toggle_domain", ("id",), True),
    "domains.delete": ("delete_domain", ("id",), True),
    "report.direct": ("report_to_direct", ("id", "domain", "reply"), True),
    "report.tunnel": ("report_keep_tunnel", ("id", "reply"), True),
    "report.close": ("report_close", ("id", "reply"), True),
    "settings.save": ("save_settings", ("values",), True),
    "settings.rollback": ("rollback_settings", ("version",), True),
}


def state_handler(store: GatewayState) -> Callable[[str, dict, str], Any]:
    """IPC handler serving a GatewayState."""
    def handle(method: str, params: dict, actor: str) -> Any:
        if method == "state.get":
            return to_wire(store)
        if method == "speed.series":
            rng = params.get("range", "24h")
            if rng not in ("24h", "7d", "30d"):
                raise ipc.IpcError("range must be 24h, 7d or 30d", "bad_request")
            return [[t.isoformat(), v] for t, v in store.speed_series(rng)]
        if method not in METHODS:
            raise ipc.IpcError(f"unknown method {method!r}", "bad_request")
        attr, names, with_actor = METHODS[method]
        args = [params[n] for n in names]  # KeyError -> bad_request
        try:
            with store.transaction():
                msg = getattr(store, attr)(*([actor or "admin"] if with_actor else []), *args)
        except ActionError as e:
            raise ipc.IpcError(str(e)) from None
        return {"message": msg}
    return handle
