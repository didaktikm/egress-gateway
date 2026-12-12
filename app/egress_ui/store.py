"""In-memory state behind the admin UI.

The supervisor socket API is not implemented yet (milestone 2), so the UI keeps its
state here and starts from demonstration data that matches the interface mockups in
docs/screenshots. Every mutation goes through a method of Store, so swapping this
module for a client of the supervisor socket does not touch routes or templates.
"""
from __future__ import annotations

import random
import re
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


class Store:
    def __init__(self, now: datetime | None = None, seed: int = 7) -> None:
        self.started = now or datetime.now().replace(microsecond=0)
        self._seed = seed
        self._load_demo(self.started)

    # ---- helpers ----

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
        return self._location(self.current)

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
        span, step = {"24h": (24, 5), "7d": (24 * 7, 60), "30d": (24 * 30, 240)}[rng]
        end = self.now()
        start = end - timedelta(hours=span)
        r = random.Random(f"{self._seed}-{rng}")
        out: list[tuple[datetime, float]] = []
        t = start
        while t <= end:
            if self._series_break - timedelta(minutes=12) <= t < self._series_break:
                v = r.uniform(9, 13)
            elif t < self._series_break:
                v = r.gauss(61, 4)
            else:
                v = r.gauss(85, 3)
            out.append((t, max(0.0, min(100.0, v))))
            t += timedelta(minutes=step)
        return out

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
        self._event("ok", "Ручное переключение выполнено, проверка пройдена", f"{prev} → {loc.name} · {actor} · {reason}")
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
        self._audit(actor, "Добавлен прямой домен", name, "OK · dnsmasq 2 с", mono=True)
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

    def dnsmasq_conf(self) -> str:
        """Content of direct-domains.conf for the active domains."""
        lines = ["# Управляется веб-интерфейсом egress. Версия v%d." % self.domains_version]
        for d in sorted(self.domains, key=lambda x: x.name):
            if d.active:
                lines.append(f"server=/{d.name}/#")
                lines.append(f"nftset=/{d.name}/4#inet#egress#direct_list4")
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

    # ---------------------------------------------------------------- demo data

    def _load_demo(self, now: datetime) -> None:
        today = now.replace(hour=0, minute=0, second=0)

        def ago(**kw) -> datetime:
            return now - timedelta(**kw)

        self.gateway_ip = "203.0.113.47"
        self.current = "Helsinki"
        self.switch_from = "Frankfurt"
        self.switch_at = ago(hours=5)
        self._series_break = self.switch_at  # demo speed history: degradation before this point
        self.pin_max_hours = 24
        self.pin: Pin | None = None
        self.locations_refreshed = now
        self.last_probe = {"mbps": 84, "rtt_ms": 38, "loss_pct": 0.0, "median_7d": 79, "ts": ago(seconds=33)}
        self.uptime_30d = 99.7
        self.routing = [("tunnel", "Через туннель (AdGuard VPN)", 71),
                        ("ru", "Напрямую, российские адреса", 22),
                        ("list", "Напрямую, прямой список доменов", 7)]
        self.rates = [("tun0", 46, 6), ("uplink0", 18, 3)]
        self.locations = [
            Location("Helsinki", "FI", 38, 79, 99.8),
            Location("Frankfurt", "DE", 44, 62, 98.9),
            Location("Amsterdam", "NL", 41, 71, 99.4),
            Location("Stockholm", "SE", 47, None, 93.1, blacklisted_until=ago(hours=-1, minutes=-38)),
            Location("Warsaw", "PL", 52, 48, 99.1),
            Location("Paris", "FR", 61, 39, 98.0),
        ]
        self.events = [
            Event(ago(seconds=33), "ok", "Проба пройдена: 84 Мбит/с, RTT 38 мс", "Helsinki · exit FI"),
            Event(ago(hours=4, minutes=22), "err", "Ручное подключение не прошло проверку, локация в чёрном списке на 6 ч",
                  "Stockholm · admin · туннель остался на Helsinki"),
            Event(self.switch_at, "warn", "Автопереключение выполнено, проверка пройдена",
                  "Frankfurt → Helsinki · 41 с"),
            Event(self.switch_at - timedelta(minutes=2), "err", "Деградация: 3 из 4 проб ниже порога",
                  "Frankfurt · 11 Мбит/с, RTT 96 мс"),
        ]

        d = lambda days, hh, mm: today - timedelta(days=days) + timedelta(hours=hh, minutes=mm)  # noqa: E731
        self.domains = [
            Domain(5, "example-pay.com", "report:41", d(1, 8, 10), "admin"),
            Domain(4, "example-delivery.io", "report:37", d(3, 16, 40), "admin"),
            Domain(3, "static.example-cdn.net", "manual", d(7, 11, 20), "admin", active=False),
            Domain(2, "lk.example-telecom.com", "manual", d(10, 10, 5), "admin"),
            Domain(1, "mail.example-partner.org", "manual", d(14, 15, 30), "admin"),
        ]
        self._next_domain_id = 5
        self.domains_version = 27
        self.domains_applied = d(1, 8, 10)

        self.reports = [
            Report(42, "Не открывается личный кабинет банка",
                   "Пишет «сервис недоступен в вашем регионе». Вчера работало, сегодня нет.",
                   "10.20.14.37", ago(minutes=11), "new",
                   [ClientDomain("lk.example-bank.com", "tunnel", 6),
                    ClientDomain("static.example-bank.com", "tunnel", 4),
                    ClientDomain("example-bank.ru", "direct-zone", 2),
                    ClientDomain("metrics.example-cdn.com", "tunnel", 1)],
                   "example-bank.com"),
            Report(41, "Платёжный сервис отвечает 403",
                   "Домен example-pay.com добавлен в прямой список в 08:10. Пользователь подтвердил, что работает.",
                   "10.20.9.12", d(1, 8, 2), "done"),
            Report(40, "Медленно грузится видеоконференция",
                   "Возможно, проблема на стороне локации Frankfurt.",
                   "10.20.22.5", d(2, 11, 40), "closed"),
        ]

        base = {"min_mbps": 20, "max_loss_pct": 5, "max_rtt_ms": 250, "degrade_bad": 3, "degrade_of": 4,
                "recover_good": 3, "cooldown_min": 30, "max_per_hour": 3, "blacklist_h": 6,
                "liveness_fail": 2, "fail_open": True}
        v11 = dict(base, min_mbps=15)
        v10 = dict(v11, cooldown_min=15)
        v9 = dict(v10, max_per_hour=5)
        self.settings_versions = [
            SettingsVersion(12, d(1, 14, 2), "admin", "min_mbps 15 → 20", base),
            SettingsVersion(11, d(3, 10, 21), "admin", "cooldown 15 → 30 мин", v11),
            SettingsVersion(10, d(8, 18, 40), "admin", "max_switches_per_hour 5 → 3", v10),
            SettingsVersion(9, d(14, 9, 12), "admin", "добавлен порог RTT", v9),
        ]

        self.audit = [
            AuditEntry(d(1, 14, 2), "admin", "Изменение настроек", "settings v12", "OK", mono=True),
            AuditEntry(d(1, 10, 10), "admin", "Ручное подключение", "Stockholm", "Проверка не пройдена · ЧС 6 ч", "err"),
            AuditEntry(d(1, 9, 32), "система", "Авто-переключение (деградация)", "Frankfurt → Helsinki", "OK · 41 с"),
            AuditEntry(d(1, 8, 10), "admin", "Добавлен прямой домен", "example-pay.com", "OK · dnsmasq 2 с", mono=True),
            AuditEntry(d(2, 17, 30), "admin", "Перезапуск клиента", "adguardvpn-cli", "OK", mono=True),
            AuditEntry(d(2, 11, 8), "admin", "Пин локации", "Amsterdam, 4 ч", "Снят досрочно", "warn"),
        ]

        # Second release (read-only in this version)
        self.xray_nodes = [
            {"name": "fra-xr-1", "cc": "DE", "site": "Hetzner · OpenTofu", "ip": "198.51.100.34", "ping": 44, "probe": 88, "ok": True},
            {"name": "hel-xr-1", "cc": "FI", "site": "Hetzner · OpenTofu", "ip": "198.51.100.21", "ping": 39, "probe": 83, "ok": True},
            {"name": "ams-xr-1", "cc": "NL", "site": "DigitalOcean · OpenTofu", "ip": "198.51.100.57", "ping": 42, "probe": 74, "ok": True},
            {"name": "waw-xr-1", "cc": "PL", "site": "Vultr · OpenTofu", "ip": "198.51.100.73", "ping": None, "probe": None, "ok": False},
            {"name": "ext-1", "cc": "TR", "site": "внешний · импорт", "ip": "192.0.2.10", "ping": 71, "probe": 35, "ok": True, "external": True},
        ]
        self.vless = {
            "node": "fra-xr-1", "version": 7, "applied": d(2, 18, 20),
            "port": 443, "flow": "xtls-rprx-vision", "fp": "chrome",
            "dest": "target-b.example.net:443", "sni": "target-b.example.net", "short_id": "6ba85179e30d4fc2",
            "pubkey": "Ap9mQ0…rT3k",
            "import": "vless://9d7e…@192.0.2.10:443?type=tcp&security=reality&flow=xtls-rprx-vision"
                      "&sni=target-c.example.org&fp=chrome&pbk=Qw3…&sid=1f2e#ext-1",
            "clients": [
                {"name": "egress-gw-01", "role": "Шлюз", "uuid": "3f1c…e2a9", "traffic": "412 ГБ", "until": "бессрочно", "active": True},
                {"name": "admin-test", "role": "Тест", "uuid": "9b20…7c44", "traffic": "1,2 ГБ", "until": "31.12", "active": True},
                {"name": "admin-test-2", "role": "Тест", "uuid": "c71e…0b18", "traffic": "0,3 ГБ", "until": "15.12", "active": False},
            ],
        }
        self.infra = {
            "plan_meta": f"tofu plan · {d(1, 14, 20):%d.%m %H:%M} · admin",
            "plan": [("+", 'module.node["hel-xr-2"].hcloud_server.this', ""),
                     ("+", 'module.node["hel-xr-2"].hcloud_firewall.this', ""),
                     ("+", 'module.node["hel-xr-2"].hcloud_primary_ip.v4', ""),
                     ("~", "module.probe.hcloud_firewall.this", "# добавить IP узла в разрешённые")],
            "jobs": [
                ("Сменить IP waw-xr-1", "ожидает подтверждения", "", "1 to replace · план от 14:05"),
                ("Создать ams-xr-1", f"{d(2, 16, 12):%d.%m %H:%M} · admin", "OK", "3 мин 40 с, узел готов"),
                ("Обновить Xray", f"{d(3, 11, 30):%d.%m %H:%M} · admin", "OK", "3 узла, по одному"),
                ("Удалить ist-xr-1", f"{d(7, 10, 2):%d.%m %H:%M} · admin", "OK", "1 to destroy"),
            ],
            "access": [("Hetzner Cloud", "токен задан"), ("DigitalOcean", "токен задан"), ("Vultr", "токен задан")],
        }


def _fmt(v) -> str:
    if isinstance(v, bool):
        return "вкл" if v else "выкл"
    return str(v)
