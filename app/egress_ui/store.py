"""Demo state for the admin UI: GatewayState seeded with the data of the mockups.

Used when the UI runs without a supervisor (no EGRESS_CORE_SOCKET), and by
`python -m egress_ui.mock_supervisor`.
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta

from egress_core.state import (  # noqa: F401  (re-exported for the UI and tests)
    ALWAYS_DIRECT_ZONES, SETTINGS_FIELDS, ActionError, AuditEntry, ClientDomain, Domain, Event,
    GatewayState, Location, Pin, Report, SettingsVersion,
)


class Store(GatewayState):
    def __init__(self, now: datetime | None = None, seed: int = 7) -> None:
        super().__init__()
        self.started = now or datetime.now().replace(microsecond=0)
        self._seed = seed
        self._load_demo(self.started)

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

