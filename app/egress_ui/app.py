"""Admin UI application: server-rendered pages over the gateway state.

State comes from the supervisor over its IPC socket when EGRESS_CORE_SOCKET is set
(ui.env sets it on the gateway). Without it, or with EGRESS_UI_BACKEND=demo, the UI
runs on in-memory demo data, which is what a local run shows.

Served on 127.0.0.1 behind a reverse proxy with TLS and SSO. The proxy passes the
signed-in user in X-Forwarded-User (oauth2-proxy also sends X-Auth-Request-User);
without it the actor is "admin", which is what a local run shows.
"""
from __future__ import annotations

import html
import os
import socket
from datetime import datetime
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from egress_ui import chart
from egress_ui.remote import RemoteStore, SupervisorUnavailable
from egress_ui.store import SETTINGS_FIELDS, ActionError, Store

HERE = Path(__file__).parent

NAV = [
    ("Управление", [
        ("overview", "/", "Обзор", "grid"),
        ("locations", "/locations", "Локации", "pin"),
        ("domains", "/domains", "Прямые домены", "globe"),
        ("reports", "/reports", "Отчёты", "chat"),
    ]),
    ("Резервный канал", [
        ("xray", "/xray", "Узлы Xray", "server"),
        ("vless", "/vless", "Конфиги VLESS", "key"),
        ("infra", "/infra", "Инфраструктура", "layers"),
    ]),
    ("Система", [
        ("settings", "/settings", "Настройки", "gear"),
        ("audit", "/audit", "Аудит", "doc"),
    ]),
]


def _ru_ago(ts: datetime, now: datetime) -> str:
    days = (now.date() - ts.date()).days
    if days == 0:
        return ts.strftime("%H:%M")
    if days == 1:
        return "вчера " + ts.strftime("%H:%M")
    return ts.strftime("%d.%m %H:%M")


def _duration(seconds: float) -> str:
    minutes = int(seconds // 60)
    h, m = divmod(minutes, 60)
    if h >= 24:
        return f"{h // 24} д {h % 24} ч"
    return f"{h} ч {m:02d} мин" if h else f"{m} мин"


def _num(v: float, digits: int = 1) -> str:
    return f"{v:.{digits}f}".replace(".", ",")


def make_store() -> Store:
    backend = os.environ.get("EGRESS_UI_BACKEND", "").strip().lower()
    sock = os.environ.get("EGRESS_CORE_SOCKET", "").strip()
    if backend == "demo" or (not sock and backend != "socket"):
        return Store()
    if not sock:
        raise RuntimeError("EGRESS_UI_BACKEND=socket needs EGRESS_CORE_SOCKET")
    return RemoteStore(sock, timeout=float(os.environ.get("EGRESS_CORE_TIMEOUT", "5")))


UNAVAILABLE_PAGE = """<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8">
<title>Супервизор недоступен · Egress Gateway</title><link rel="stylesheet" href="/static/app.css"></head>
<body><main class="content"><div class="flash err" role="alert"><b>Супервизор недоступен.</b>
Веб-интерфейс не получил состояние шлюза, поэтому ничего не показывает и не меняет.
Проверьте <span class="mono">systemctl status egress-supervisor</span>. Страница обновится сама.</div>
<p class="muted mono">{detail}</p></main><script>setTimeout(function(){{location.reload()}},5000)</script></body></html>"""


def create_app(store: Store | None = None) -> FastAPI:
    app = FastAPI(title="egress admin", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store = store or make_store()

    @app.middleware("http")
    async def refresh_state(request: Request, call_next):
        # Every page is rendered from a fresh snapshot; static files and probes skip it.
        path = request.url.path
        if request.method == "GET" and not path.startswith("/static/") and path != "/healthz":
            try:
                await run_in_threadpool(app.state.store.refresh)
            except SupervisorUnavailable as e:
                if path.startswith("/api/"):
                    return JSONResponse({"error": "supervisor unavailable"}, status_code=503)
                return HTMLResponse(UNAVAILABLE_PAGE.format(detail=html.escape(str(e))), status_code=503)
        return await call_next(request)

    @app.exception_handler(SupervisorUnavailable)
    async def unavailable(request: Request, exc: SupervisorUnavailable):
        return HTMLResponse(UNAVAILABLE_PAGE.format(detail=html.escape(str(exc))), status_code=503)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["num"] = _num
    templates.env.globals["SETTINGS_FIELDS"] = SETTINGS_FIELDS

    brand = os.environ.get("EGRESS_BRAND", "amber|data").split("|", 1)
    gateway_name = os.environ.get("EGRESS_GATEWAY_NAME") or socket.gethostname()
    admin_group = os.environ.get("EGRESS_ADMIN_GROUP", "egress-admins")

    def actor(request: Request) -> str:
        h = request.headers
        return (h.get("x-forwarded-user") or h.get("x-auth-request-user") or "admin").strip()[:64]

    def render(request: Request, page: str, template: str, **ctx) -> HTMLResponse:
        st: Store = app.state.store
        now = st.now()
        user = actor(request)
        display = "Администратор" if user == "admin" else user
        initials = "".join(p[0] for p in display.replace(".", " ").split()[:2]).upper() or "А"
        if display == "Администратор":
            initials = "АД"
        title = next(label for _, items in NAV for key, _, label, _ in items if key == page)
        return templates.TemplateResponse(request, template, {
            "st": st, "now": now, "page": page, "page_title": title, "nav": NAV,
            "brand": brand, "gateway_name": gateway_name, "admin_group": admin_group,
            "user_display": display, "user_initials": initials[:2],
            "flash_ok": request.query_params.get("ok"), "flash_err": request.query_params.get("err"),
            "ago": lambda ts: _ru_ago(ts, now), **ctx,
        })

    async def form_of(request: Request) -> dict[str, str]:
        # Same-origin check: the UI only posts to itself; a foreign Origin means CSRF.
        origin = request.headers.get("origin")
        if origin and origin != "null":
            host = request.headers.get("x-forwarded-host") or request.headers.get("host", "")
            if urlsplit(origin).netloc != host:
                raise HTTPException(403, "cross-origin request")
        body = (await request.body()).decode("utf-8", errors="replace")
        return {k: v[-1] for k, v in parse_qs(body, keep_blank_values=True).items()}

    def back(path: str, ok: str | None = None, err: str | None = None, **extra: str) -> RedirectResponse:
        q = {k: v for k, v in {"ok": ok, "err": err, **extra}.items() if v}
        return RedirectResponse(path + ("?" + urlencode(q) if q else ""), status_code=303)

    async def act(request: Request, path: str, fn: Callable[[dict[str, str], str], str]) -> RedirectResponse:
        form = await form_of(request)
        try:
            return back(path, ok=await run_in_threadpool(fn, form, actor(request)))
        except ActionError as e:
            return back(path, err=str(e))
        except SupervisorUnavailable:
            return back(path, err="Супервизор недоступен, действие не выполнено.")

    # ------------------------------------------------------------ health

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/status")
    def api_status() -> dict:
        st: Store = app.state.store
        return {
            "state": "up", "location": st.current, "exit_ip": st.gateway_ip,
            "since": st.switch_at.isoformat(), "fail_open": st.settings["fail_open"],
            "pin": st.pin.location if st.pin_active else None, "open_reports": st.open_reports,
        }

    # ------------------------------------------------------------ pages

    @app.get("/", response_class=HTMLResponse)
    def overview(request: Request, range: str = "24h"):
        st: Store = app.state.store
        if range not in ("24h", "7d", "30d"):
            range = "24h"
        series = st.speed_series(range)
        sc = chart.build(series, st.settings["min_mbps"], st.switch_at) if len(series) >= 2 else None
        since = (st.now() - st.switch_at).total_seconds()
        return render(request, "overview", "overview.html", chart=sc, range=range,
                      since=_duration(since), events=st.events[:5])

    @app.get("/locations", response_class=HTMLResponse)
    def locations(request: Request, connect: str = ""):
        st: Store = app.state.store
        default = connect or next((loc.name for loc in st.sorted_locations()
                                   if st.location_status(loc) == "available"), "")
        return render(request, "locations", "locations.html", connect_to=default)

    @app.get("/domains", response_class=HTMLResponse)
    def domains(request: Request, q: str = "", source: str = "all", domain: str = "", comment: str = "",
                history: int = 0):
        st: Store = app.state.store
        rows = st.domains
        if source == "manual":
            rows = [d for d in rows if d.source == "manual"]
        elif source == "report":
            rows = [d for d in rows if d.source != "manual"]
        if q:
            rows = [d for d in rows if q.strip().lower() in d.name]
        hist = None
        if history:
            try:
                hist = (next(d for d in st.domains if d.id == history), st.domain_history(history))
            except (StopIteration, ActionError):
                hist = None
        return render(request, "domains", "domains.html", rows=rows, q=q, source=source,
                      counts=st.domain_counts(), new_domain=domain, new_comment=comment,
                      preview=request.query_params.get("preview"), hist=hist,
                      show_versions=request.query_params.get("versions") == "1")

    @app.get("/domains/direct-domains.conf", response_class=PlainTextResponse)
    def domains_conf():
        return app.state.store.dnsmasq_conf()

    @app.get("/reports", response_class=HTMLResponse)
    def reports(request: Request):
        return render(request, "reports", "reports.html")

    @app.get("/settings", response_class=HTMLResponse)
    def settings(request: Request):
        return render(request, "settings", "settings.html")

    @app.get("/audit", response_class=HTMLResponse)
    def audit(request: Request):
        return render(request, "audit", "audit.html")

    @app.get("/xray", response_class=HTMLResponse)
    def xray(request: Request):
        return render(request, "xray", "xray.html")

    @app.get("/vless", response_class=HTMLResponse)
    def vless(request: Request):
        return render(request, "vless", "vless.html")

    @app.get("/infra", response_class=HTMLResponse)
    def infra(request: Request):
        return render(request, "infra", "infra.html")

    # ------------------------------------------------------------ actions

    @app.post("/actions/restart-client")
    async def restart_client(request: Request):
        return await act(request, "/", lambda f, a: app.state.store.restart_client(a))

    @app.post("/locations/connect")
    async def connect(request: Request):
        return await act(request, "/locations",
                         lambda f, a: app.state.store.connect(a, f.get("location", ""), f.get("reason", "")))

    @app.post("/locations/pin")
    async def pin(request: Request):
        def do(f, a):
            try:
                hours = int(f.get("hours") or 0)
            except ValueError:
                raise ActionError("Срок пина — целое число часов.") from None
            return app.state.store.set_pin(a, f.get("location", ""), hours, f.get("reason", ""))
        return await act(request, "/locations", do)

    @app.post("/locations/unpin")
    async def unpin(request: Request):
        return await act(request, "/locations", lambda f, a: app.state.store.clear_pin(a))

    @app.post("/locations/unblacklist")
    async def unblacklist(request: Request):
        return await act(request, "/locations", lambda f, a: app.state.store.unblacklist(a, f.get("location", "")))

    @app.post("/locations/refresh")
    async def refresh(request: Request):
        return await act(request, "/locations", lambda f, a: app.state.store.refresh_locations(a))

    @app.post("/domains/add")
    async def domain_add(request: Request):
        form = await form_of(request)
        st: Store = app.state.store
        dom, comment = form.get("domain", ""), form.get("comment", "")
        try:
            if form.get("op") == "preview":
                msg = await run_in_threadpool(st.preview_domain, dom)
                return back("/domains", preview=msg, domain=dom, comment=comment)
            return back("/domains", ok=await run_in_threadpool(st.add_domain, actor(request), dom, comment))
        except ActionError as e:
            return back("/domains", err=str(e), domain=dom, comment=comment)
        except SupervisorUnavailable:
            return back("/domains", err="Супервизор недоступен, действие не выполнено.", domain=dom, comment=comment)

    @app.post("/domains/{domain_id}/toggle")
    async def domain_toggle(request: Request, domain_id: int):
        return await act(request, "/domains", lambda f, a: app.state.store.toggle_domain(a, domain_id))

    @app.post("/domains/{domain_id}/delete")
    async def domain_delete(request: Request, domain_id: int):
        return await act(request, "/domains", lambda f, a: app.state.store.delete_domain(a, domain_id))

    @app.post("/reports/{report_id}/{op}")
    async def report_action(request: Request, report_id: int, op: str):
        st: Store = app.state.store
        ops = {
            "direct": lambda f, a: st.report_to_direct(a, report_id, f.get("domain", ""), f.get("reply", "")),
            "tunnel": lambda f, a: st.report_keep_tunnel(a, report_id, f.get("reply", "")),
            "close": lambda f, a: st.report_close(a, report_id, f.get("reply", "")),
        }
        if op not in ops:
            raise HTTPException(404)
        return await act(request, "/reports", ops[op])

    @app.post("/settings")
    async def settings_save(request: Request):
        return await act(request, "/settings", lambda f, a: app.state.store.save_settings(a, f))

    @app.post("/settings/rollback/{version}")
    async def settings_rollback(request: Request, version: int):
        return await act(request, "/settings", lambda f, a: app.state.store.rollback_settings(a, version))

    return app


app = create_app()
