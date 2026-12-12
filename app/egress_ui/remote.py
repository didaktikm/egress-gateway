"""The UI's view of the supervisor over the IPC socket.

RemoteStore has the same interface as the demo Store, so routes and templates do not
know which one they use. It keeps a snapshot of the supervisor's state (method
"state.get") that is refreshed before every page, and sends every action as an IPC
call; the supervisor validates, applies, writes the audit entry and answers with the
message shown to the administrator.

store_handler() is the other side of the same contract on top of a demo Store. It is
what `python -m egress_ui.mock_supervisor` serves, and it is the reference for the
supervisor's implementation of these methods.
"""
from __future__ import annotations

import dataclasses
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from egress_core import ipc
from egress_ui.store import (
    ActionError, AuditEntry, ClientDomain, Domain, Event, Location, Pin, Report, SettingsVersion, Store,
)

PROTOCOL_VERSION = 1


class SupervisorUnavailable(RuntimeError):
    pass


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


def to_wire(store: Store) -> dict:
    snap = {name: _enc(getattr(store, name)) for name in _FIELDS}
    snap["last_probe"] = _enc(store.last_probe)
    snap["protocol"] = PROTOCOL_VERSION
    return snap


def apply_wire(store: Store, snap: dict) -> None:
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
            v = dict(v, applied=_dt(v.get("applied")))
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


def store_handler(store: Store) -> Callable[[str, dict, str], Any]:
    """IPC handler that serves a Store: the reference implementation of the contract."""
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
            msg = getattr(store, attr)(*([actor or "admin"] if with_actor else []), *args)
        except ActionError as e:
            raise ipc.IpcError(str(e)) from None
        return {"message": msg}
    return handle


# ---------------------------------------------------------------- client store


class RemoteStore(Store):
    """Store whose state lives in the supervisor."""

    def __init__(self, socket_path: str | Path, timeout: float = 5.0) -> None:  # noqa: D107
        self.socket_path = Path(socket_path)
        self.timeout = timeout
        self.started = self.now()
        self._snapshot_ok = False
        self.pin = None

    def _call(self, method: str, params: dict | None = None, actor: str = "") -> Any:
        try:
            return ipc.call(self.socket_path, method, params, actor, self.timeout)
        except ipc.Unavailable as e:
            raise SupervisorUnavailable(str(e)) from e
        except ipc.IpcError as e:
            if e.code == "rejected":
                raise ActionError(str(e)) from None
            raise SupervisorUnavailable(f"{method}: {e.code}: {e}") from e

    def refresh(self) -> None:
        snap = self._call("state.get")
        if snap.get("protocol") != PROTOCOL_VERSION:
            raise SupervisorUnavailable(f"protocol {snap.get('protocol')!r}, UI expects {PROTOCOL_VERSION}")
        apply_wire(self, snap)
        self._snapshot_ok = True

    def speed_series(self, rng: str) -> list[tuple[datetime, float]]:
        return [(datetime.fromisoformat(t), float(v)) for t, v in self._call("speed.series", {"range": rng})]

    def _action(self, method: str, actor: str, **params: Any) -> str:
        result = self._call(method, params, actor)
        self.refresh()
        return str((result or {}).get("message", "Готово."))

    # Actions: same signatures as Store, executed by the supervisor.
    def restart_client(self, actor):
        return self._action("tunnel.restart", actor)

    def connect(self, actor, name, reason):
        return self._action("location.connect", actor, location=name, reason=reason)

    def set_pin(self, actor, name, hours, reason):
        return self._action("location.pin", actor, location=name, hours=hours, reason=reason)

    def clear_pin(self, actor):
        return self._action("location.unpin", actor)

    def unblacklist(self, actor, name):
        return self._action("location.unblacklist", actor, location=name)

    def refresh_locations(self, actor):
        return self._action("locations.refresh", actor)

    def preview_domain(self, raw):
        return str(self._call("domains.preview", {"domain": raw})["message"])

    def add_domain(self, actor, raw, comment):
        return self._action("domains.add", actor, domain=raw, comment=comment)

    def toggle_domain(self, actor, domain_id):
        return self._action("domains.toggle", actor, id=domain_id)

    def delete_domain(self, actor, domain_id):
        return self._action("domains.delete", actor, id=domain_id)

    def report_to_direct(self, actor, report_id, domain, reply):
        return self._action("report.direct", actor, id=report_id, domain=domain, reply=reply)

    def report_keep_tunnel(self, actor, report_id, reply):
        return self._action("report.tunnel", actor, id=report_id, reply=reply)

    def report_close(self, actor, report_id, reply):
        return self._action("report.close", actor, id=report_id, reply=reply)

    def save_settings(self, actor, form):
        return self._action("settings.save", actor, values=dict(form))

    def rollback_settings(self, actor, version):
        return self._action("settings.rollback", actor, version=version)
