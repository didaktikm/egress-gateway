"""The supervisor's gateway state: GatewayState plus persistence and side effects.

Every action served over IPC runs in transaction(): on success the state document
is saved and new audit and event rows are written; on any failure the in-memory
state is restored, so a failed dnsmasq restart or tunnel switch leaves nothing half
applied. Only the supervisor writes gateway files and restarts services; the UI is
unprivileged and acts through the socket (docs/ui-ipc.md).

Probes and automatic failover (egress_core.controller) are wired in milestone 2;
until then the speed chart and probe figures stay empty.
"""
from __future__ import annotations

import logging
import os
import subprocess
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Sequence

from egress_core.config import CoreConfig
from egress_core.db import Database
from egress_core.state import ActionError, AuditEntry, Event, GatewayState, Location, SettingsVersion
from egress_core.wire import apply_wire, to_wire

log = logging.getLogger(__name__)

Runner = Callable[[Sequence[str]], subprocess.CompletedProcess]
PERSISTED = ("current", "switch_from", "switch_at", "pin", "locations", "domains", "domains_version",
             "domains_applied", "reports", "settings_versions")


def run_command(argv: Sequence[str], timeout: float = 90) -> subprocess.CompletedProcess:
    return subprocess.run(list(argv), capture_output=True, text=True, timeout=timeout, check=False)


def write_atomic(path: Path, content: str, mode: int = 0o644) -> None:
    """Write via a temp file in the same directory and rename: readers never see a partial file."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


class Supervisor(GatewayState):
    def __init__(self, cfg: CoreConfig, db: Database, runner: Runner = run_command) -> None:
        super().__init__()
        self.cfg = cfg
        self.db = db
        self.run = runner
        self.direct_upstream = cfg.direct_upstream
        self.pin_max_hours = cfg.pin_max_hours
        self._pending_audit: list[AuditEntry] = []
        self._pending_events: list[Event] = []
        self._deferred_error: str | None = None

        snap = db.load_state()
        if snap:
            apply_wire(self, {k: v for k, v in snap.items() if k in PERSISTED})
            self._next_domain_id = max((d.id for d in self.domains), default=0)
        else:
            self._first_start()
        # Locations from the config that the state does not know yet are added at the end.
        known = {loc.name for loc in self.locations}
        self.locations += [Location(n, "", 0, None, 0.0) for n in cfg.locations if n not in known]
        if not self.current and self.locations:
            self.current = self.locations[0].name
        self._load_history()

    def _first_start(self) -> None:
        t, s = self.cfg.thresholds, self.cfg.switching
        values = {
            "min_mbps": t.min_mbps, "max_loss_pct": t.max_loss_pct, "max_rtt_ms": t.max_rtt_ms,
            "degrade_bad": t.degrade_bad, "degrade_of": t.degrade_of, "recover_good": t.recover_good,
            "cooldown_min": s.cooldown_degraded_s // 60, "max_per_hour": s.max_per_hour,
            "blacklist_h": s.blacklist_ttl_s // 3600, "liveness_fail": self.cfg.liveness_fail_threshold,
            "fail_open": self._read_fail_open(),
        }
        self.settings_versions = [SettingsVersion(1, self.now(), "система", "начальные значения из supervisor.yaml", values)]
        self.domains = self._read_existing_domains()
        self._next_domain_id = len(self.domains)
        self.domains_version = 1
        self.db.save_state({k: v for k, v in to_wire(self).items() if k in PERSISTED})

    def _read_fail_open(self) -> bool:
        try:
            return self.cfg.fail_open_file.read_text().strip() not in ("0", "false", "off")
        except OSError:
            return self.cfg.failover.fail_open

    def _read_existing_domains(self) -> list:
        """Import domains from a direct-domains.conf written before the supervisor managed it."""
        from egress_core.state import Domain  # local: only needed on first start
        names: list[str] = []
        try:
            for line in self.cfg.direct_domains.read_text(encoding="utf-8").splitlines():
                if line.startswith(("server=/", "nftset=/")):
                    name = line.split("/")[1]
                    if name and name not in names:
                        names.append(name)
        except OSError:
            pass
        now = self.now()
        return [Domain(i + 1, n, "manual", now, "импорт") for i, n in enumerate(names)]

    def _load_history(self) -> None:
        self.audit = [AuditEntry(datetime.fromisoformat(ts), a, act, o, r, k, bool(m))
                      for ts, a, act, o, r, k, m in self.db.audit()]
        self.events = [Event(datetime.fromisoformat(ts), lvl, title, detail)
                       for ts, lvl, title, detail in self.db.events()]

    # ---- history goes to the database once the action succeeds

    def _audit(self, actor, action, obj, result, kind="ok", mono=False) -> None:
        super()._audit(actor, action, obj, result, kind, mono)
        self._pending_audit.append(self.audit[0])
        log.info("audit: %s %s %s -> %s", actor, action, obj, result)

    def _event(self, level, title, detail) -> None:
        super()._event(level, title, detail)
        self._pending_events.append(self.events[0])

    @contextmanager
    def transaction(self):
        before = to_wire(self)
        self._pending_audit, self._pending_events, self._deferred_error = [], [], None
        try:
            yield
        except BaseException:
            apply_wire(self, before)
            self._pending_audit, self._pending_events = [], []
            raise
        for a in reversed(self._pending_audit):
            self.db.add_audit(a.ts, a.actor, a.action, a.obj, a.result, a.kind, a.mono)
        for e in reversed(self._pending_events):
            self.db.add_event(e.ts, e.level, e.title, e.detail)
        self.db.save_state({k: v for k, v in to_wire(self).items() if k in PERSISTED})
        if self._deferred_error:
            msg, self._deferred_error = self._deferred_error, None
            raise ActionError(msg)

    # ---- side effects

    def _cmd(self, argv: Sequence[str], what: str, **subst: str) -> None:
        argv = [a.format(**subst) for a in argv]
        try:
            res = self.run(argv)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise ActionError(f"{what}: {e}") from None
        if res.returncode != 0:
            detail = (res.stderr or res.stdout or "").strip().splitlines()[-1:] or [f"код {res.returncode}"]
            raise ActionError(f"{what}: {detail[0]}")

    def _apply_domains(self) -> None:
        super()._apply_domains()
        path = self.cfg.direct_domains
        try:
            previous = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            previous = None
        write_atomic(path, self.dnsmasq_conf())
        try:
            self._cmd(self.cfg.commands.dnsmasq_test, "dnsmasq не принял конфиг")
            self._cmd(self.cfg.commands.dnsmasq_restart, "dnsmasq не перезапустился")
        except ActionError:
            if previous is not None:
                write_atomic(path, previous)
            else:
                path.unlink(missing_ok=True)
            try:
                self._cmd(self.cfg.commands.dnsmasq_restart, "dnsmasq")
            except ActionError:
                log.error("dnsmasq did not restart with the previous direct-domains.conf either")
            raise

    def save_settings(self, actor, form):
        msg = super().save_settings(actor, form)
        write_atomic(self.cfg.fail_open_file, "1\n" if self.settings["fail_open"] else "0\n", mode=0o640)
        return msg

    def rollback_settings(self, actor, version):
        msg = super().rollback_settings(actor, version)
        write_atomic(self.cfg.fail_open_file, "1\n" if self.settings["fail_open"] else "0\n", mode=0o640)
        return msg

    def connect(self, actor, name, reason):
        prev = self.current
        loc = self._location(name)
        if loc.name != prev and not self.is_blacklisted(loc) and reason.strip():
            try:
                self._cmd(self.cfg.commands.tunnel_connect, f"Подключение к {loc.name} не удалось",
                          location=loc.name)
            except ActionError as e:
                # Not raised here: the blacklist and the audit row must be committed first.
                loc.blacklisted_until = self.now() + timedelta(hours=self.settings["blacklist_h"])
                self._audit(actor, "Ручное подключение", loc.name,
                            f"Проверка не пройдена · ЧС {self.settings['blacklist_h']} ч", "err")
                self._event("err", "Ручное подключение не прошло проверку, локация в чёрном списке",
                            f"{loc.name} · {actor} · туннель остался на {prev}")
                self._deferred_error = (f"{e}. Локация в чёрном списке на {self.settings['blacklist_h']} ч, "
                                        f"туннель остался на {prev}.")
                return self._deferred_error
        return super().connect(actor, name, reason)

    def restart_client(self, actor):
        self._cmd(self.cfg.commands.tunnel_disconnect, "Клиент не остановился")
        self._cmd(self.cfg.commands.tunnel_connect, "Клиент не подключился", location=self.current)
        return super().restart_client(actor)

    def refresh_locations(self, actor):
        # Parsing `adguardvpn-cli list-locations` needs a real host to confirm its output format.
        return super().refresh_locations(actor)

    # ---- probes (written by the probe loop in milestone 2)

    def record_probe(self, location: str, mbps: float | None, rtt_ms: float | None, loss_pct: float | None,
                     ok: bool) -> None:
        now = self.now()
        self.db.add_probe(now, location, mbps, rtt_ms, loss_pct, ok)
        self.last_probe = {"mbps": mbps, "rtt_ms": rtt_ms, "loss_pct": loss_pct, "ts": now}

    def speed_series(self, rng: str) -> list[tuple[datetime, float]]:
        hours = {"24h": 24, "7d": 24 * 7, "30d": 24 * 30}[rng]
        return [(datetime.fromisoformat(ts), float(v))
                for ts, v in self.db.probes_since(self.now() - timedelta(hours=hours))]
