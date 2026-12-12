import pytest
from fastapi.testclient import TestClient

from egress_ui.app import create_app
from egress_ui.store import ActionError, Store

PAGES = ["/", "/locations", "/domains", "/reports", "/settings", "/audit", "/xray", "/vless", "/infra"]


@pytest.fixture
def client():
    return TestClient(create_app(Store()))


def post(client, url, **data):
    return client.post(url, data=data, follow_redirects=False)


@pytest.mark.parametrize("path", PAGES)
def test_every_page_renders_with_sidebar_and_status(client, path):
    r = client.get(path)
    assert r.status_code == 200
    assert "Прямые домены" in r.text and "Аудит" in r.text
    assert "UP · Helsinki" in r.text
    assert 'aria-current="page"' in r.text


@pytest.mark.parametrize("rng", ["24h", "7d", "30d", "bogus"])
def test_overview_chart_ranges(client, rng):
    r = client.get("/", params={"range": rng})
    assert r.status_code == 200
    assert '<svg class="chart"' in r.text


def test_static_assets_are_served(client):
    assert client.get("/static/app.css").status_code == 200
    assert client.get("/static/app.js").status_code == 200


def test_add_domain_applies_new_list_version(client):
    r = post(client, "/domains/add", domain="Example-Bank.com", comment="из отчёта #42", op="add")
    assert r.status_code == 303 and "ok=" in r.headers["location"]
    page = client.get("/domains").text
    assert "example-bank.com" in page and "Из отчёта #42" in page and "v28" in page
    assert "nftset=/example-bank.com/4#inet#egress#direct_dyn4" in client.get("/domains/direct-domains.conf").text


def test_preview_does_not_change_list(client):
    r = post(client, "/domains/add", domain="example-bank.com", op="preview")
    assert "preview=" in r.headers["location"]
    assert "example-bank.com" not in client.get("/domains/direct-domains.conf").text


@pytest.mark.parametrize("bad", ["", "not a domain", "bank.ru", "банк.рф", "x.su", "10.0.0.1", "-a.com"])
def test_add_domain_rejects_invalid_and_always_direct(client, bad):
    r = post(client, "/domains/add", domain=bad, op="add")
    assert "err=" in r.headers["location"]


def test_idn_is_converted_to_punycode():
    assert Store.normalize_domain("https://Пример.com/path") == "xn--e1afmkfd.com"


def test_toggle_and_delete_domain(client):
    st = client.app.state.store
    d = st.domains[0]
    post(client, f"/domains/{d.id}/toggle")
    assert d.active is False
    post(client, f"/domains/{d.id}/delete")
    assert all(x.id != d.id for x in st.domains)
    assert st.audit[0].action == "Удалён прямой домен"


def test_domain_search_filters_rows(client):
    r = client.get("/domains", params={"q": "telecom"})
    assert "lk.example-telecom.com" in r.text and "example-pay.com</td>" not in r.text


def test_manual_connect_switches_location(client):
    r = post(client, "/locations/connect", location="Amsterdam", reason="жалоба на скорость")
    assert "ok=" in r.headers["location"]
    assert "UP · Amsterdam" in client.get("/").text


def test_connect_requires_reason_and_rejects_blacklisted(client):
    assert "err=" in post(client, "/locations/connect", location="Amsterdam", reason=" ").headers["location"]
    assert "err=" in post(client, "/locations/connect", location="Stockholm", reason="x").headers["location"]
    assert client.app.state.store.current == "Helsinki"


def test_unblacklist_then_connect(client):
    post(client, "/locations/unblacklist", location="Stockholm")
    post(client, "/locations/connect", location="Stockholm", reason="проверка")
    assert client.app.state.store.current == "Stockholm"


def test_pin_and_unpin(client):
    assert "err=" in post(client, "/locations/pin", location="Helsinki", hours="4", reason="").headers["location"]
    assert "err=" in post(client, "/locations/pin", location="Helsinki", hours="48", reason="x").headers["location"]
    post(client, "/locations/pin", location="Helsinki", hours="4", reason="тест")
    assert client.app.state.store.pin_active
    assert "Снять пин" in client.get("/locations").text
    post(client, "/locations/unpin")
    assert not client.app.state.store.pin_active


def test_settings_save_creates_version(client):
    st = client.app.state.store
    form = {k: str(st.settings[k]) for k in st.settings if k not in ("degrade_bad", "degrade_of", "fail_open")}
    form.update(degrade_bad="2 из 5", min_mbps="25")  # fail_open unchecked → off
    r = post(client, "/settings", **form)
    assert "ok=" in r.headers["location"]
    assert st.settings_versions[0].version == 13
    assert st.settings["min_mbps"] == 25 and st.settings["degrade_of"] == 5 and st.settings["fail_open"] is False
    assert "Порог 25 Мбит/с" in client.get("/").text


@pytest.mark.parametrize("field,value", [("min_mbps", "abc"), ("min_mbps", "0"), ("degrade_bad", "5 из 4")])
def test_settings_validation(client, field, value):
    st = client.app.state.store
    form = {k: str(st.settings[k]) for k in st.settings if k not in ("degrade_bad", "degrade_of", "fail_open")}
    form.update(degrade_bad="3 из 4", fail_open="on")
    form[field] = value
    assert "err=" in post(client, "/settings", **form).headers["location"]
    assert st.settings_versions[0].version == 12


def test_settings_rollback(client):
    post(client, "/settings/rollback/11")
    st = client.app.state.store
    assert st.settings_versions[0].version == 13 and st.settings["min_mbps"] == 15


def test_report_to_direct_list_closes_report(client):
    st = client.app.state.store
    post(client, "/reports/42/direct", domain="example-bank.com", reply="")
    assert st.open_reports == 0
    assert any(d.name == "example-bank.com" and d.report_id == 42 for d in st.domains)


def test_report_keep_tunnel(client):
    post(client, "/reports/42/tunnel", reply="Сервис работает только из РФ, проверим позже.")
    st = client.app.state.store
    assert st.reports[0].status == "closed"
    assert client.post("/reports/42/bogus", data={}).status_code == 404


def test_actor_comes_from_proxy_header(client):
    client.post("/actions/restart-client", headers={"X-Forwarded-User": "ivanov"}, follow_redirects=False)
    assert client.app.state.store.audit[0].actor == "ivanov"
    assert "ivanov" in client.get("/", headers={"X-Forwarded-User": "ivanov"}).text


def test_cross_origin_post_is_rejected(client):
    r = client.post("/actions/restart-client", headers={"Origin": "https://evil.example"}, follow_redirects=False)
    assert r.status_code == 403
    ok = client.post("/actions/restart-client", headers={"Origin": "http://testserver"}, follow_redirects=False)
    assert ok.status_code == 303


def test_api_status(client):
    assert client.get("/api/status").json()["location"] == "Helsinki"


def test_store_rejects_unknown_location():
    with pytest.raises(ActionError):
        Store().connect("admin", "Atlantis", "x")
