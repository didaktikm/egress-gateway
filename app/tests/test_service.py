import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from egress_core.config import CoreConfig, load_config, parse_duration
from egress_core.db import Database
from egress_core.service import Supervisor
from egress_core.state import ActionError
from egress_core.wire import state_handler
from egress_ui.app import create_app
from egress_ui.remote import RemoteStore
from tests.test_ipc import Server


class FakeRunner:
    def __init__(self):
        self.calls = []
        self.fail = set()  # first argv word or argv[1] to fail

    def __call__(self, argv):
        self.calls.append(list(argv))
        code = 1 if (argv[0] in self.fail or (len(argv) > 1 and argv[1] in self.fail)) else 0
        return subprocess.CompletedProcess(argv, code, "", "boom" if code else "")


@pytest.fixture
def cfg(tmp_path):
    (tmp_path / "var").mkdir()
    return CoreConfig(
        state_dir=tmp_path / "var", socket=tmp_path / "core.sock", fail_open_file=tmp_path / "var" / "fail_open",
        direct_domains=tmp_path / "direct-domains.conf", locations=["Helsinki", "Frankfurt", "Amsterdam"],
        direct_upstream="77.88.8.8",
    )


@pytest.fixture
def runner():
    return FakeRunner()


def make(cfg, runner):
    return Supervisor(cfg, Database(cfg.database), runner)


def act(sup, method, actor="ivanov", **params):
    return state_handler(sup)(method, params, actor)


def test_first_start_takes_settings_from_config_and_imports_domains(cfg, runner):
    cfg.direct_domains.write_text("server=/old.example.com/#\n", encoding="utf-8")
    sup = make(cfg, runner)
    assert sup.settings_versions[0].version == 1
    assert sup.settings["min_mbps"] == 20 and sup.settings["fail_open"] is True
    assert [d.name for d in sup.domains] == ["old.example.com"]
    assert sup.current == "Helsinki"


def test_add_domain_writes_conf_restarts_dnsmasq_and_persists(cfg, runner):
    sup = make(cfg, runner)
    act(sup, "domains.add", domain="Example-Bank.com", comment="")
    conf = cfg.direct_domains.read_text(encoding="utf-8")
    assert "server=/example-bank.com/77.88.8.8" in conf
    assert "nftset=/example-bank.com/4#inet#egress#direct_dyn4" in conf
    assert ["systemctl", "restart", "dnsmasq"] in runner.calls
    again = make(cfg, runner)  # restart of the supervisor
    assert [d.name for d in again.domains] == ["example-bank.com"]
    assert again.audit[0].actor == "ivanov" and again.audit[0].obj == "example-bank.com"


def test_failed_dnsmasq_restart_rolls_everything_back(cfg, runner):
    sup = make(cfg, runner)
    act(sup, "domains.add", domain="a.example.com", comment="")
    before = cfg.direct_domains.read_text(encoding="utf-8")
    runner.fail.add("--test")
    with pytest.raises(Exception) as e:
        act(sup, "domains.add", domain="b.example.com", comment="")
    assert "dnsmasq" in str(e.value)
    assert [d.name for d in sup.domains] == ["a.example.com"]
    assert cfg.direct_domains.read_text(encoding="utf-8") == before
    assert [d.name for d in make(cfg, runner).domains] == ["a.example.com"]


def test_settings_save_writes_fail_open_file(cfg, runner):
    sup = make(cfg, runner)
    form = {k: str(v) for k, v in sup.settings.items() if k not in ("degrade_bad", "degrade_of", "fail_open")}
    form["degrade_bad"] = "3 из 4"
    act(sup, "settings.save", values=form)  # fail_open unchecked
    assert cfg.fail_open_file.read_text() == "0\n"
    assert make(cfg, runner).settings_versions[0].version == 2


def test_connect_runs_cli_and_failed_connect_blacklists(cfg, runner):
    sup = make(cfg, runner)
    act(sup, "location.connect", location="Frankfurt", reason="тест")
    assert sup.current == "Frankfurt"
    assert runner.calls[-1] == ["adguardvpn-cli", "connect", "-l", "Frankfurt"]
    runner.fail.add("connect")
    with pytest.raises(Exception) as e:
        act(sup, "location.connect", location="Amsterdam", reason="тест")
    assert "чёрном списке" in str(e.value)
    assert sup.current == "Frankfurt"
    ams = next(loc for loc in make(cfg, runner).locations if loc.name == "Amsterdam")
    assert ams.blacklisted_until is not None
    assert make(cfg, runner).audit[0].kind == "err"


def test_probes_feed_speed_series(cfg, runner):
    sup = make(cfg, runner)
    assert sup.speed_series("24h") == []
    sup.record_probe("Helsinki", 80.0, 40.0, 0.0, True)
    sup.record_probe("Helsinki", 82.0, 41.0, 0.0, True)
    assert [v for _, v in sup.speed_series("24h")] == [80.0, 82.0]


def test_ui_over_socket_against_the_real_supervisor(cfg, runner, tmp_path):
    sup = make(cfg, runner)
    with Server(cfg.socket, state_handler(sup)):
        client = TestClient(create_app(RemoteStore(cfg.socket)))
        for path in ["/", "/locations", "/domains", "/reports", "/settings", "/audit"]:
            r = client.get(path)
            assert r.status_code == 200, path
        assert "проб ещё не было" in client.get("/").text
        r = client.post("/domains/add", data={"domain": "example-bank.com", "op": "add"},
                        headers={"X-Forwarded-User": "petrov"}, follow_redirects=False)
        assert "ok=" in r.headers["location"]
        assert "example-bank.com" in cfg.direct_domains.read_text(encoding="utf-8")
        assert "petrov" in client.get("/audit").text


def test_config_reads_supervisor_yaml_template_values(tmp_path):
    f = tmp_path / "supervisor.yaml"
    f.write_text("""
locations: {preferred: [Helsinki, Frankfurt]}
liveness: {interval: 30s, fail_threshold: 2}
thresholds: {min_mbps: 25, max_rtt_ms: 250, max_loss_pct: 5, degrade_window: {bad: 2, of: 5}, recover_good: 3}
failover: {fail_open: true}
switching: {verify_timeout: 60s, cooldown_degraded: 30m, max_per_hour: 3, blacklist_ttl: 6h, failed_retry: 15m}
pin: {max_duration: 24h}
dns: {direct_upstream: "77.88.8.8"}
commands:
  tunnel_connect: [/opt/egress/bin/adguardvpn-cli, connect, -l, "{location}"]
paths: {state_dir: /opt/egress/var, socket: /opt/egress/run/core.sock,
        fail_open_file: /opt/egress/var/fail_open, direct_domains: /opt/egress/etc/direct-domains.conf}
""", encoding="utf-8")
    cfg = load_config(f)
    assert cfg.locations == ["Helsinki", "Frankfurt"]
    assert (cfg.thresholds.min_mbps, cfg.thresholds.degrade_bad, cfg.thresholds.degrade_of) == (25, 2, 5)
    assert cfg.switching.blacklist_ttl_s == 6 * 3600 and cfg.pin_max_hours == 24
    assert cfg.commands.tunnel_connect[0] == "/opt/egress/bin/adguardvpn-cli"
    assert cfg.database == Path("/opt/egress/var/egress.db")


@pytest.mark.parametrize("raw,sec", [("30s", 30), ("15m", 900), ("6h", 21600), ("1d", 86400), (45, 45)])
def test_parse_duration(raw, sec):
    assert parse_duration(raw) == sec


def test_unknown_location_is_rejected(cfg, runner):
    with pytest.raises(ActionError):
        make(cfg, runner).connect("x", "Atlantis", "r")


def test_second_release_pages_render_without_xray_data(cfg, runner):
    sup = make(cfg, runner)
    with Server(cfg.socket, state_handler(sup)):
        client = TestClient(create_app(RemoteStore(cfg.socket)))
        for path in ["/xray", "/vless", "/infra"]:
            assert client.get(path).status_code == 200, path
