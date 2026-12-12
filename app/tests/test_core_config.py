from pathlib import Path

import pytest
from pydantic import ValidationError

from egress_core.config import load_config

SAMPLE = """
paths:
  state_dir: /opt/egress/var
  socket: /opt/egress/run/core.sock
  fail_open_file: /opt/egress/var/fail_open
  direct_domains: /opt/egress/etc/direct-domains.conf
failover:
  fail_open: false
"""


def test_load_config_reads_paths_and_failover(tmp_path: Path):
    f = tmp_path / "supervisor.yaml"
    f.write_text(SAMPLE, encoding="utf-8")
    cfg = load_config(f)
    assert cfg.socket == Path("/opt/egress/run/core.sock")
    assert cfg.failover.fail_open is False


def test_missing_path_is_rejected(tmp_path: Path):
    f = tmp_path / "supervisor.yaml"
    f.write_text("paths: {}\n", encoding="utf-8")
    with pytest.raises(KeyError):
        load_config(f)
