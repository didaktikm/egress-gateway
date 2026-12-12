"""Admin UI application. Milestone 1: health endpoint only."""
from __future__ import annotations

from fastapi import FastAPI

app = FastAPI(title="egress admin", docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}
