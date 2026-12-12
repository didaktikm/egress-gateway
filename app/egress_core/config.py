"""Loading and validating supervisor.yaml."""
from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class Failover(BaseModel):
    fail_open: bool = True


class CoreConfig(BaseModel):
    state_dir: Path
    socket: Path
    fail_open_file: Path
    direct_domains: Path
    failover: Failover = Field(default_factory=Failover)


def load_config(path: Path) -> CoreConfig:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    paths = raw.get("paths", {})
    return CoreConfig(
        state_dir=paths["state_dir"],
        socket=paths["socket"],
        fail_open_file=paths["fail_open_file"],
        direct_domains=paths["direct_domains"],
        failover=Failover(**raw.get("failover", {})),
    )
