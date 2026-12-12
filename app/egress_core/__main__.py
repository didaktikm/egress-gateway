"""Entry point: python -m egress_core --config /opt/egress/etc/supervisor.yaml"""
from __future__ import annotations

import argparse
import logging
from pathlib import Path

from egress_core.config import load_config


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="egress_core")
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config(args.config)
    logging.getLogger("egress_core").info("config loaded, fail_open=%s", cfg.failover.fail_open)
    # Milestone 2: probes, state machine and failover go here.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
