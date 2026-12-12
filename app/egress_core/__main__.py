"""Entry point: python -m egress_core --config /opt/egress/etc/supervisor.yaml"""
from __future__ import annotations

import argparse
import asyncio
import logging
import signal
from pathlib import Path

from egress_core import ipc
from egress_core.config import load_config
from egress_core.db import Database
from egress_core.service import Supervisor
from egress_core.wire import state_handler

log = logging.getLogger("egress_core")


async def serve(sup: Supervisor, socket_path: Path) -> None:
    server = await ipc.serve(socket_path, state_handler(sup), mode=0o660)
    log.info("serving the admin UI on %s", socket_path)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    # Milestone 2: probe and liveness loops feed sup.record_probe() and the Controller here.
    async with server:
        await stop.wait()
    log.info("stopping")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="egress_core")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--check", action="store_true", help="load the config and the state, then exit")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config(args.config)
    log.info("config loaded, fail_open=%s, locations=%d", cfg.failover.fail_open, len(cfg.locations))
    db = Database(cfg.database)
    try:
        sup = Supervisor(cfg, db)
        if args.check:
            return 0
        asyncio.run(serve(sup, cfg.socket))
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
