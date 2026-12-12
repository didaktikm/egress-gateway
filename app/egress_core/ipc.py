"""Local IPC between the supervisor and the admin UI.

Transport: a Unix stream socket (paths.socket in supervisor.yaml, EGRESS_CORE_SOCKET
for the UI). Access control is the socket file's owner and mode, set by the server.

Framing: one JSON object per line, UTF-8, at most MAX_LINE bytes.

    request:  {"id": 1, "method": "location.connect", "params": {...}, "actor": "ivanov"}
    response: {"id": 1, "result": ...}
          or  {"id": 1, "error": {"code": "rejected", "message": "текст для администратора"}}

Error codes: "rejected" (the action is not allowed; the message is shown to the
administrator as is), "bad_request" (malformed frame, unknown method or parameters),
"internal" (a bug on the server side).

A connection may carry several requests in sequence; the client in this module opens
one connection per call, which keeps it stateless and safe to use from threads.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
from pathlib import Path
from typing import Any, Awaitable, Callable

MAX_LINE = 16 * 1024 * 1024
log = logging.getLogger(__name__)


class IpcError(Exception):
    """Raised by a handler to answer with an error, and by call() when the server does."""

    def __init__(self, message: str, code: str = "rejected") -> None:
        super().__init__(message)
        self.code = code


class Unavailable(ConnectionError):
    """The server cannot be reached or broke the connection."""


Handler = Callable[[str, dict, str], Any | Awaitable[Any]]


# ---------------------------------------------------------------- client


def call(path: str | Path, method: str, params: dict | None = None, actor: str = "",
         timeout: float = 5.0) -> Any:
    """Send one request and return its result. Blocking; meant for short local calls."""
    frame = json.dumps({"id": 1, "method": method, "params": params or {}, "actor": actor},
                       ensure_ascii=False).encode() + b"\n"
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(os.fspath(path))
            s.sendall(frame)
            buf = bytearray()
            while not buf.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > MAX_LINE:
                    raise Unavailable("response too large")
    except (OSError, socket.timeout) as e:
        raise Unavailable(f"{path}: {e}") from e
    if not buf:
        raise Unavailable(f"{path}: connection closed without a response")
    try:
        resp = json.loads(buf)
    except ValueError as e:
        raise Unavailable(f"{path}: malformed response") from e
    if "error" in resp:
        err = resp["error"] or {}
        raise IpcError(str(err.get("message", "error")), str(err.get("code", "rejected")))
    return resp.get("result")


# ---------------------------------------------------------------- server


async def _handle(handler: Handler, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            try:
                line = await reader.readline()
            except (asyncio.LimitOverrunError, ValueError):
                await _reply(writer, None, error=("bad_request", "frame too large"))
                return
            if not line:
                return
            rid = None
            try:
                req = json.loads(line)
                if not isinstance(req, dict) or not isinstance(req.get("method"), str):
                    raise ValueError("method is required")
                rid = req.get("id")
                params = req.get("params") or {}
                if not isinstance(params, dict):
                    raise ValueError("params must be an object")
                result = handler(req["method"], params, str(req.get("actor") or ""))
                if asyncio.iscoroutine(result):
                    result = await result
            except IpcError as e:
                await _reply(writer, rid, error=(e.code, str(e)))
            except (ValueError, TypeError, KeyError) as e:
                await _reply(writer, rid, error=("bad_request", str(e)))
            except Exception:  # noqa: BLE001 — one bad request must not kill the server
                log.exception("ipc handler failed")
                await _reply(writer, rid, error=("internal", "internal error"))
            else:
                await _reply(writer, rid, result=result)
    finally:
        writer.close()


async def _reply(writer: asyncio.StreamWriter, rid: Any, result: Any = None,
                 error: tuple[str, str] | None = None) -> None:
    body: dict = {"id": rid}
    if error:
        body["error"] = {"code": error[0], "message": error[1]}
    else:
        body["result"] = result
    writer.write(json.dumps(body, ensure_ascii=False, default=str).encode() + b"\n")
    await writer.drain()


async def serve(path: str | Path, handler: Handler, mode: int = 0o660) -> asyncio.AbstractServer:
    """Start serving on a Unix socket. A stale socket file from a previous run is replaced."""
    path = Path(path)
    if path.is_socket():
        path.unlink()
    server = await asyncio.start_unix_server(
        lambda r, w: _handle(handler, r, w), path=os.fspath(path), limit=MAX_LINE)
    os.chmod(path, mode)
    return server
