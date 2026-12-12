"""The UI's view of the supervisor over the IPC socket.

RemoteStore has the same interface as the demo Store, so routes and templates do not
know which one they use. It keeps a snapshot of the supervisor's state (method
"state.get") that is refreshed before every page, and sends every action as an IPC
call; the supervisor validates, applies, writes the audit entry and answers with the
message shown to the administrator.

The other side of the contract is egress_core.wire.state_handler(), which the
supervisor serves and `python -m egress_ui.mock_supervisor` serves over the demo Store.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from egress_core import ipc
from egress_core.state import ActionError
from egress_core.wire import PROTOCOL_VERSION, apply_wire, state_handler as store_handler  # noqa: F401
from egress_ui.store import Store


class SupervisorUnavailable(RuntimeError):
    pass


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
