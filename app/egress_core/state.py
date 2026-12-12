"""Gateway state model and administrator actions, shared by the supervisor and the UI.

Pure logic, no I/O: validation, audit entries and the messages shown to the
administrator live here, so the supervisor and the UI's demo mode behave the same.
"""
from __future__ import annotations

import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta

ALWAYS_DIRECT_ZONES = ("ru", "xn--p1ai", "su")  # .ru, .рф, .su
_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")


class ActionError(ValueError):
    """A user action was rejected; the message is shown to the administrator as is."""


# ---------------------------------------------------------------- models


@dataclass
class Location:
    name: str
    cc: str
    ping_ms: int
    speed_mbps: int | None
    uptime_pct: float
    blacklisted_until: datetime | None = None


@dataclass
class Pin:
    location: str
    hours: int
    reason: str
    since: datetime

    @property
    def until(self) -> datetime:
        return self.since + timedelta(hours=self.hours)


@dataclass
class Event:
    ts: datetime
    level: str  # ok | warn | err
    title: str
    detail: str


@dataclass
class Domain:
    id: int
    name: str
    source: str  # "manual" or "report:<id>"
    added: datetime
    author: str
    active: bool = True

    @property
    def report_id(self) -> int | None:
        return int(self.source.split(":", 1)[1]) if self.source.startswith("report:") else None


@dataclass
class ClientDomain:
    name: str
    route: str  # tunnel | direct-zone | direct-list
    count: int


@dataclass
class Report:
    id: int
    title: str
    text: str
    client_ip: str
    ts: datetime
    status: str = "new"  # new | done | closed
    domains: list[ClientDomain] = field(default_factory=list)
    suggestion: str = ""


@dataclass
class AuditEntry:
    ts: datetime
    actor: str
    action: str
    obj: str
    result: str
    kind: str = "ok"  # ok | err | warn
    mono: bool = False


@dataclass
class SettingsVersion:
    version: int
    ts: datetime
    author: str
    change: str
    values: dict


SETTINGS_FIELDS: list[tuple[str, str, str, int, int]] = [
    # key, label, hint, min, max
    ("min_mbps", "Минимальная скорость, Мбит/с", "Ниже этого значения проба считается плохой.", 1, 10000),
    ("max_loss_pct", "Максимум потерь, %", "Потери по серии пингов через tun0.", 0, 100),
    ("max_rtt_ms", "Максимум RTT, мс", "Медиана по серии.", 1, 10000),
    ("degrade_bad", "Плохих проб из последних N", "Порог для состояния DEGRADED.", 1, 20),
    ("recover_good", "Хороших проб для возврата в UP", "Защита от флаппинга.", 1, 20),
    ("cooldown_min", "Cooldown после переключения, мин",
     "Только для деградации. Обрыв обрабатывается сразу, в пределах лимита в час.", 0, 1440),
    ("max_per_hour", "Макс. переключений в час", "При достижении лимита — алерт, без переключения.", 1, 60),
    ("blacklist_h", "Чёрный список локации, ч", "Время, на которое локация исключается после неудачи.", 1, 168),
    ("liveness_fail", "Обрыв: проб до переключения", "Liveness-проверка каждые 30 с.", 1, 20),
]


# ---------------------------------------------------------------- store


class GatewayState:
    """Gateway state and every administrator action on it, without I/O.

    The supervisor subclasses it to persist state and to apply side effects
    (dnsmasq, tunnel); the UI's demo Store subclasses it with demonstration data.
    """

    def __init__(self) -> None:
        now = self.now()
        self.started = now
        self.gateway_ip = ""
        self.current = ""
        self.switch_from = ""
        self.switch_at = now
        self.pin_max_hours = 24
        self.pin: Pin | None = None
        self.locations_refreshed = now
        self.last_probe: dict = {}
        self.uptime_30d: float | None = None
        self.routing: list = []
        self.rates: list = []
        self.locations: list[Location] = []
        self.events: list[Event] = []
        self.domains: list[Domain] = []
        self._next_domain_id = 0
        self.domains_version = 0
        self.domains_applied = now
        self.reports: list[Report] = []
        self.settings_versions: list[SettingsVersion] = []
        self.audit: list[AuditEntry] = []
        self.xray_nodes: list = []
        self.vless: dict = {}
        self.infra: dict = {}

    # ---- helpers ----

    @contextmanager
    def transaction(self):
        """Wraps every action served over IPC. The supervisor rolls back and persists here."""
        yield

    def refresh(self) -> None:
        """Re-read state before a page is rendered. The in-memory store is always current."""

    def now(self) -> datetime:
        return datetime.now().replace(microsecond=0)

    def _location(self, name: str) -> Location:
        for loc in self.locations:
            if loc.name == name:
                return loc
        raise ActionError(f"Неизвестная локация: {name}")

    def _audit(self, actor: str, action: str, obj: str, result: str, kind: str = "ok", mono: bool = False) -> None:
        self.audit.insert(0, AuditEntry(self.now(), actor, action, obj, result, kind, mono))

    def _event(self, level: str, title: str, detail: str) -> None:
        self.events.insert(0, Event(self.now(), level, title, detail))

    # ---- derived state ----

    @property
    def current_location(self) -> Location:
        try:
            return self._location(self.current)
        except ActionError:
            return Location(self.current or "—", "", 0, None, 0.0)

    def is_blacklisted(self, loc: Location) -> bool:
        return loc.blacklisted_until is not None and loc.blacklisted_until > self.now()

    def location_status(self, loc: Location) -> str:
        if loc.name == self.current:
            return "current"
        if self.is_blacklisted(loc):
            return "blacklisted"
        return "available"

    def sorted_locations(self) -> list[Location]:
        return sorted(self.locations, key=lambda loc: loc.ping_ms)

    @property
    def pin_active(self) -> bool:
        return self.pin is not None and self.pin.until > self.now()

    @property
    def open_reports(self) -> int:
        return sum(1 for r in self.reports if r.status == "new")

    def domain_counts(self) -> dict[str, int]:
        manual = sum(1 for d in self.domains if d.source == "manual")
        return {"all": len(self.domains), "manual": manual, "report": len(self.domains) - manual}

    def speed_series(self, rng: str) -> list[tuple[datetime, float]]:
        """Tunnel speed history for the chart; empty until probes have been recorded."""
        return []

    # ---- actions: tunnel and locations ----

    def restart_client(self, actor: str) -> str:
        self._audit(actor, "Перезапуск клиента", "adguardvpn-cli", "OK", mono=True)
        self._event("ok", "Клиент перезапущен", f"{self.current} · {actor}")
        return "Клиент AdGuard VPN перезапущен, туннель поднят."

    def connect(self, actor: str, name: str, reason: str) -> str:
        loc = self._location(name)
        reason = reason.strip()
        if not reason:
            raise ActionError("Укажите причину ручного переключения.")
        if loc.name == self.current:
            raise ActionError(f"{loc.name} уже текущая локация.")
        if self.is_blacklisted(loc):
            raise ActionError(f"{loc.name} в чёрном списке до {loc.blacklisted_until:%H:%M}. Сначала снимите блокировку.")
        prev = self.current
        self.current = loc.name
        self.switch_at = self.now()
        self.switch_from = prev
        if self.pin_active:
            self._audit(actor, "Пин локации", f"{self.pin.location}", "Снят досрочно", "warn")
            self.pin = None
        self._audit(actor, "Ручное подключение", f"{prev} → {loc.name}", "OK")
        self._event("ok", "Ручное переключение выполнено", f"{prev} → {loc.name} · {actor} · {reason}")
        return f"Туннель переключён: {prev} → {loc.name}."

    def set_pin(self, actor: str, name: str, hours: int, reason: str) -> str:
        loc = self._location(name)
        reason = reason.strip()
        if not reason:
            raise ActionError("Причина пина — обязательное поле.")
        if not 1 <= hours <= self.pin_max_hours:
            raise ActionError(f"Срок пина от 1 до {self.pin_max_hours} ч.")
        if loc.name != self.current:
            raise ActionError("Закрепить можно только текущую локацию. Сначала подключитесь к ней.")
        self.pin = Pin(loc.name, hours, reason, self.now())
        self._audit(actor, "Пин локации", f"{loc.name}, {hours} ч", "OK")
        return f"Локация {loc.name} закреплена на {hours} ч."

    def clear_pin(self, actor: str) -> str:
        if not self.pin_active:
            raise ActionError("Пин не активен.")
        self._audit(actor, "Пин локации", f"{self.pin.location}", "Снят досрочно", "warn")
        self.pin = None
        return "Пин снят, автоматика снова переключает по деградации."

    def unblacklist(self, actor: str, name: str) -> str:
        loc = self._location(name)
        if not self.is_blacklisted(loc):
            raise ActionError(f"{loc.name} не в чёрном списке.")
        loc.blacklisted_until = None
        self._audit(actor, "Снятие с чёрного списка", loc.name, "OK")
        return f"{loc.name} снова доступна для переключения."

    def refresh_locations(self, actor: str) -> str:
        self.locations_refreshed = self.now()
        return f"Список локаций обновлён: {len(self.locations)}."

    # ---- actions: direct domains ----

    @staticmethod
    def normalize_domain(raw: str) -> str:
        name = raw.strip().lower().rstrip(".")
        for prefix in ("https://", "http://"):
            if name.startswith(prefix):
                name = name[len(prefix):]
        name = name.split("/", 1)[0]
        if name.startswith("*."):
            name = name[2:]
        if not name:
            raise ActionError("Введите домен.")
        try:
            ascii_name = name.encode("idna").decode("ascii")
        except UnicodeError:
            raise ActionError(f"Некорректный домен: {raw.strip()}") from None
        labels = ascii_name.split(".")
        if len(labels) < 2 or len(ascii_name) > 253 or not all(_LABEL.match(lbl) for lbl in labels):
            raise ActionError(f"Некорректный домен: {raw.strip()}")
        if labels[-1].isdigit():
            raise ActionError("Нужен домен, а не IP-адрес.")
        if labels[-1] in ALWAYS_DIRECT_ZONES:
            raise ActionError("Зоны .ru, .рф и .su и так идут напрямую, добавлять их не нужно.")
        return ascii_name

    def preview_domain(self, raw: str) -> str:
        name = self.normalize_domain(raw)
        if any(d.name == name for d in self.domains):
            raise ActionError(f"{name} уже в списке.")
        return f"Будет добавлено: server=/{name}/ и ipset для {name} и всех поддоменов."

    def add_domain(self, actor: str, raw: str, comment: str) -> str:
        name = self.normalize_domain(raw)
        if any(d.name == name for d in self.domains):
            raise ActionError(f"{name} уже в списке.")
        m = re.search(r"#\s*(\d+)", comment or "")
        source = f"report:{m.group(1)}" if m and any(r.id == int(m.group(1)) for r in self.reports) else "manual"
        self._next_domain_id += 1
        self.domains.insert(0, Domain(self._next_domain_id, name, source, self.now(), actor))
        self._apply_domains()
        self._audit(actor, "Добавлен прямой домен", name, "OK · dnsmasq перезапущен", mono=True)
        return f"{name} добавлен, список v{self.domains_version} применён."

    def toggle_domain(self, actor: str, domain_id: int) -> str:
        d = self._domain(domain_id)
        d.active = not d.active
        self._apply_domains()
        self._audit(actor, "Прямой домен " + ("включён" if d.active else "выключен"), d.name, "OK", mono=True)
        return f"{d.name}: {'включён' if d.active else 'выключен'}, список v{self.domains_version} применён."

    def delete_domain(self, actor: str, domain_id: int) -> str:
        d = self._domain(domain_id)
        self.domains.remove(d)
        self._apply_domains()
        self._audit(actor, "Удалён прямой домен", d.name, "OK", mono=True)
        return f"{d.name} удалён, список v{self.domains_version} применён."

    def domain_history(self, domain_id: int) -> list[AuditEntry]:
        d = self._domain(domain_id)
        return [a for a in self.audit if a.obj == d.name]

    def _domain(self, domain_id: int) -> Domain:
        for d in self.domains:
            if d.id == domain_id:
                return d
        raise ActionError("Домен не найден.")

    def _apply_domains(self) -> None:
        self.domains_version += 1
        self.domains_applied = self.now()

    direct_upstream = ""  # resolver for direct domains; the supervisor sets it from supervisor.yaml

    def dnsmasq_conf(self) -> str:
        """Content of direct-domains.conf: resolve each active domain directly and put its
        addresses into the direct_dyn4 set, which nftables routes past the tunnel."""
        lines = [f"# Управляется супервизором egress по командам веб-интерфейса. Версия v{self.domains_version}."]
        for d in sorted(self.domains, key=lambda x: x.name):
            if d.active:
                if self.direct_upstream:
                    lines.append(f"server=/{d.name}/{self.direct_upstream}")
                lines.append(f"nftset=/{d.name}/4#inet#egress#direct_dyn4")
        return "\n".join(lines) + "\n"

    # ---- actions: reports ----

    def _report(self, report_id: int) -> Report:
        for r in self.reports:
            if r.id == report_id:
                return r
        raise ActionError("Отчёт не найден.")

    def report_to_direct(self, actor: str, report_id: int, domain: str, reply: str) -> str:
        r = self._report(report_id)
        msg = self.add_domain(actor, domain, f"из отчёта #{r.id}")
        r.status = "done"
        r.text = reply.strip() or f"Домен {self.normalize_domain(domain)} добавлен в прямой список."
        return msg

    def report_keep_tunnel(self, actor: str, report_id: int, reply: str) -> str:
        r = self._report(report_id)
        r.status = "closed"
        r.text = reply.strip() or "Оставлено через туннель."
        self._audit(actor, "Отчёт закрыт", f"#{r.id}", "Оставлено через туннель")
        return f"Отчёт #{r.id} закрыт, трафик остаётся в туннеле."

    def report_close(self, actor: str, report_id: int, reply: str) -> str:
        r = self._report(report_id)
        r.status = "closed"
        if reply.strip():
            r.text = reply.strip()
        self._audit(actor, "Отчёт закрыт", f"#{r.id}", "OK")
        return f"Отчёт #{r.id} закрыт."

    # ---- actions: settings ----

    @property
    def settings(self) -> dict:
        return self.settings_versions[0].values

    def save_settings(self, actor: str, form: dict[str, str]) -> str:
        values: dict = {}
        for key, label, _hint, lo, hi in SETTINGS_FIELDS:
            raw = (form.get(key) or "").strip()
            if key == "degrade_bad":
                m = re.fullmatch(r"(\d+)\s*(?:из|of|/)\s*(\d+)", raw)
                if not m:
                    raise ActionError(f"{label}: формат «3 из 4».")
                bad, of = int(m.group(1)), int(m.group(2))
                if not 1 <= bad <= of <= hi:
                    raise ActionError(f"{label}: нужно 1 ≤ плохих ≤ N ≤ {hi}.")
                values["degrade_bad"], values["degrade_of"] = bad, of
                continue
            try:
                num = int(raw)
            except ValueError:
                raise ActionError(f"{label}: нужно целое число.") from None
            if not lo <= num <= hi:
                raise ActionError(f"{label}: от {lo} до {hi}.")
            values[key] = num
        values["fail_open"] = form.get("fail_open") in ("on", "true", "1")
        old = self.settings
        changes = [f"{k} {_fmt(old.get(k))} → {_fmt(v)}" for k, v in values.items() if old.get(k) != v]
        if not changes:
            raise ActionError("Изменений нет.")
        v = self.settings_versions[0].version + 1
        self.settings_versions.insert(0, SettingsVersion(v, self.now(), actor, ", ".join(changes), values))
        self._audit(actor, "Изменение настроек", f"settings v{v}", "OK", mono=True)
        return f"Настройки сохранены как v{v}."

    def rollback_settings(self, actor: str, version: int) -> str:
        target = next((s for s in self.settings_versions if s.version == version), None)
        if target is None:
            raise ActionError("Версия не найдена.")
        if target is self.settings_versions[0]:
            raise ActionError("Это текущая версия.")
        v = self.settings_versions[0].version + 1
        self.settings_versions.insert(
            0, SettingsVersion(v, self.now(), actor, f"откат к v{version}", dict(target.values))
        )
        self._audit(actor, "Откат настроек", f"settings v{version} → v{v}", "OK", mono=True)
        return f"Настройки откачены к v{version}, сохранены как v{v}."


def _fmt(v) -> str:
    if isinstance(v, bool):
        return "вкл" if v else "выкл"
    return str(v)
