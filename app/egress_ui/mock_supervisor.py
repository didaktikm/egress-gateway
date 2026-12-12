"""Stand-in supervisor for local development: serves the demo Store over the IPC socket.

    python -m egress_ui.mock_supervisor --socket /tmp/egress.sock
    EGRESS_CORE_SOCKET=/tmp/egress.sock uvicorn egress_ui.app:app --reload
"""
from __future__ import annotations

import argparse
import asyncio
import logging

from egress_core import ipc
from egress_ui.remote import store_handler
from egress_ui.store import Store


async def _main(path: str) -> None:
    server = await ipc.serve(path, store_handler(Store()), mode=0o600)
    logging.getLogger("mock_supervisor").info("serving demo state on %s", path)
    async with server:
        await server.serve_forever()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="egress_ui.mock_supervisor")
    parser.add_argument("--socket", default="/tmp/egress.sock")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        asyncio.run(_main(args.socket))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
