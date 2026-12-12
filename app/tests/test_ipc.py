import asyncio
import threading

import pytest
from fastapi.testclient import TestClient

from egress_core import ipc
from egress_ui.app import create_app, make_store
from egress_ui.remote import RemoteStore, store_handler
from egress_ui.store import ActionError, Store


class Server:
    """Runs an IPC server in a background event loop for the duration of a test."""

    def __init__(self, path, handler):
        self.path, self.handler = path, handler
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        self.server = asyncio.run_coroutine_threadsafe(ipc.serve(self.path, self.handler), self.loop).result(5)
        return self

    async def _drain(self):
        # Runs on the server's loop: asyncio objects are not thread-safe.
        self.server.close()
        tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.server.wait_closed()

    def __exit__(self, *exc):
        asyncio.run_coroutine_threadsafe(self._drain(), self.loop).result(5)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()


@pytest.fixture
def sock(tmp_path):
    return tmp_path / "egress.sock"


@pytest.fixture
def supervisor(sock):
    backing = Store()
    with Server(sock, store_handler(backing)):
        yield backing


# ---- transport


def test_call_roundtrip_and_errors(sock):
    def handler(method, params, actor):
        if method == "echo":
            return {"params": params, "actor": actor}
        if method == "deny":
            raise ipc.IpcError("нельзя")
        if method == "async":
            async def later():
                return 42
            return later()
        raise RuntimeError("boom")

    with Server(sock, handler):
        assert sock.stat().st_mode & 0o777 == 0o660
        assert ipc.call(sock, "echo", {"a": "б"}, "ivanov") == {"params": {"a": "б"}, "actor": "ivanov"}
        assert ipc.call(sock, "async") == 42
        with pytest.raises(ipc.IpcError) as e:
            ipc.call(sock, "deny")
        assert (e.value.code, str(e.value)) == ("rejected", "нельзя")
        with pytest.raises(ipc.IpcError) as e:
            ipc.call(sock, "crash")
        assert e.value.code == "internal"


def test_call_to_missing_socket_is_unavailable(sock):
    with pytest.raises(ipc.Unavailable):
        ipc.call(sock, "state.get", timeout=0.5)


def test_server_answers_malformed_frames(sock):
    import json
    import socket as s
    with Server(sock, lambda m, p, a: "ok"):
        c = s.socket(s.AF_UNIX)
        c.connect(str(sock))
        c.sendall(b"not json\n" + json.dumps({"id": 7, "method": "x"}).encode() + b"\n")
        f = c.makefile("rb")
        assert json.loads(f.readline())["error"]["code"] == "bad_request"
        assert json.loads(f.readline()) == {"id": 7, "result": "ok"}
        c.close()


# ---- RemoteStore against the reference handler


def test_remote_snapshot_matches_backing_store(sock, supervisor):
    remote = RemoteStore(sock)
    remote.refresh()
    assert remote.current == supervisor.current
    assert [d.name for d in remote.domains] == [d.name for d in supervisor.domains]
    assert remote.settings == supervisor.settings
    assert remote.reports[0].domains[0].name == "lk.example-bank.com"
    assert remote.is_blacklisted(next(loc for loc in remote.locations if loc.name == "Stockholm"))
    assert len(remote.speed_series("24h")) == len(supervisor.speed_series("24h"))


def test_remote_actions_run_on_supervisor(sock, supervisor):
    remote = RemoteStore(sock)
    remote.refresh()
    msg = remote.connect("ivanov", "Amsterdam", "жалоба")
    assert "Amsterdam" in msg
    assert supervisor.current == remote.current == "Amsterdam"
    assert supervisor.audit[0].actor == "ivanov"
    with pytest.raises(ActionError):
        remote.add_domain("ivanov", "bank.ru", "")


def test_ui_pages_and_forms_over_socket(sock, supervisor):
    client = TestClient(create_app(RemoteStore(sock)))
    for path in ["/", "/locations", "/domains", "/reports", "/settings", "/audit", "/xray", "/vless", "/infra"]:
        assert client.get(path).status_code == 200, path
    r = client.post("/domains/add", data={"domain": "example-bank.com", "op": "add"}, follow_redirects=False)
    assert "ok=" in r.headers["location"]
    assert any(d.name == "example-bank.com" for d in supervisor.domains)
    r = client.post("/locations/connect", data={"location": "Stockholm", "reason": "x"}, follow_redirects=False)
    assert "err=" in r.headers["location"]


def test_ui_shows_unavailable_page_without_supervisor(sock):
    client = TestClient(create_app(RemoteStore(sock, timeout=0.5)))
    r = client.get("/")
    assert r.status_code == 503 and "Супервизор недоступен" in r.text
    assert client.get("/api/status").status_code == 503
    assert client.get("/healthz").status_code == 200
    r = client.post("/actions/restart-client", follow_redirects=False)
    assert "err=" in r.headers["location"]


def test_backend_selection(monkeypatch, tmp_path):
    monkeypatch.delenv("EGRESS_CORE_SOCKET", raising=False)
    monkeypatch.delenv("EGRESS_UI_BACKEND", raising=False)
    assert type(make_store()) is Store
    monkeypatch.setenv("EGRESS_CORE_SOCKET", str(tmp_path / "s"))
    assert isinstance(make_store(), RemoteStore)
    monkeypatch.setenv("EGRESS_UI_BACKEND", "demo")
    assert type(make_store()) is Store
