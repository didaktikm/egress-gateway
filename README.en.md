# egress-gateway

[![Build status](https://github.com/didaktikm/egress-gateway/actions/workflows/egress-role.yml/badge.svg)](https://github.com/didaktikm/egress-gateway/actions/workflows/egress-role.yml)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)

**Languages:** [Русский](README.md) · English

Infrastructure as code for a **Debian-based egress gateway**. Users of a corporate network reach the internet through one gateway. The gateway sends foreign traffic through a commercial VPN tunnel, keeps corporate networks and domestic destinations direct, and supports controlled fallback paths.

> **Status: pre-release.** This repository contains the Ansible role, its templates, and its tests. The gateway application (supervisor and admin UI) is developed separately and is not included here.

---

## Contents

- [Features](#features)
- [Architecture](#architecture)
- [Repository layout](#repository-layout)
- [Requirements](#requirements)
- [Quick start](#quick-start)
- [Configuration](#configuration)
- [Testing](#testing)
- [Security notes](#security-notes)
- [Roadmap](#roadmap)
- [License](#license)

## Features

- **Traffic classes** selected with `fwmark` and policy routing:
  - corporate networks: direct;
  - domestic (RU) destinations: direct, resolved by sets derived from the RIPE database;
  - everything else: through the primary tunnel.
- **nftables ruleset**: NAT, MSS clamping, IPv6 blocked on the forwarding path, DNS-over-TLS and known DoH endpoints blocked, enforcement for the fixed-exit class.
- **Fail-open as a runtime switch.** When fail-open is on, traffic falls back to the direct path if the tunnel drops. When it is off, an `unreachable` rule blocks foreign traffic until the tunnel returns.
- **Split DNS** with dnsmasq: domestic zones to a domestic resolver, corporate zone to corporate DNS, everything else through the tunnel. Query logging for the central log system.
- **systemd-native**: units are ordered so routing and firewall rules exist before clients connect. Services run with hardening options.
- **Single root**: everything the role installs or writes lives under `/opt/egress`. The only exceptions dictated by the OS are systemd units, one sysctl drop-in, and one `conf-file=` line in the system dnsmasq config.
- **Optional release-2 components** (disabled by default): a reserve channel on Xray (VLESS + Reality) and a fixed-exit class on a dedicated node.

## Admin web interface

> Screenshots are a **mockup** with demo data. Addresses are from documentation ranges, and no real traffic is shown. The interface is implemented in `app/egress_ui` (FastAPI + Jinja2, no JS build). Until the supervisor exposes its state over the socket, the UI runs on in-memory demo data; the second-release pages (Xray, VLESS, infrastructure) only show the mockup.
>
> Run locally: `cd app && python3.11 -m venv .venv && . .venv/bin/activate && pip install -r requirements.lock && pip install --no-deps -e . && uvicorn egress_ui.app:app --reload`, then open http://127.0.0.1:8000. Tests: `pip install pytest httpx && pytest -q`. Talking to the supervisor over its socket: [docs/ui-ipc.md](docs/ui-ipc.md) (in Russian).

| | |
|---|---|
| [![Overview](docs/screenshots/01-overview.png)](docs/screenshots/01-overview.png) | **Overview.** Gateway status, current location, speed, 24-hour chart with the degradation zone, routing, and events. |
| [![Locations](docs/screenshots/02-locations.png)](docs/screenshots/02-locations.png) | **Locations.** Location table with measurements, location pinning, manual switching. |
| [![Direct domains](docs/screenshots/03-direct-domains.png)](docs/screenshots/03-direct-domains.png) | **Direct domains.** Domains that bypass the tunnel, applied to dnsmasq. |
| [![Reports](docs/screenshots/04-reports.png)](docs/screenshots/04-reports.png) | **Problem reports.** Domains a client requested in the last 10 minutes. |
| [![Settings](docs/screenshots/05-settings.png)](docs/screenshots/05-settings.png) | **Settings.** Switching thresholds, fail-open toggle, and version history. |
| [![Audit](docs/screenshots/06-audit.png)](docs/screenshots/06-audit.png) | **Audit.** Log of administrator actions. |
| [![Xray nodes](docs/screenshots/07-xray-nodes.png)](docs/screenshots/07-xray-nodes.png) | **Xray nodes.** Reserve VLESS + Reality nodes (release 2). |
| [![VLESS configs](docs/screenshots/08-vless-config.png)](docs/screenshots/08-vless-config.png) | **VLESS configs.** Clients and `vless://` link import (release 2). |
| [![Infrastructure](docs/screenshots/09-infra.png)](docs/screenshots/09-infra.png) | **Infrastructure.** OpenTofu plan and job queue (release 2). |

## Architecture

```
corporate clients ──► corporate VPN ──► gateway (Debian 12)
                                          ├─ dnsmasq         split DNS, query log
                                          ├─ nftables        filtering, NAT, MSS clamp
                                          ├─ policy routing  fwmark → routing tables
                                          ├─ tun0            primary tunnel (AdGuard VPN CLI)
                                          ├─ tun1            reserve tunnel (Xray, optional)
                                          ├─ tun2            fixed exit (optional)
                                          └─ WAN             direct path (domestic, corporate, fail-open)
```

Startup order is enforced by systemd: `egress-ruleset` (nftables and routing) runs before `dnsmasq` and `egress-supervisor`.

## Repository layout

```
.
├── .github/workflows/egress-role.yml   CI: lint, syntax check, Molecule
├── LICENSE
├── docs/screenshots/                   скриншоты интерфейса (макет)
└── ansible/
    ├── ansible.cfg
    ├── site.yml                        playbook entry point
    ├── requirements-dev.txt            pinned tooling for lint and tests
    ├── inventories/
    │   └── test/                       example inventory and variables
    └── roles/egress/
        ├── defaults/main.yml           all tunables, documented inline
        ├── tasks/                      stages: preflight, packages, users, sysctl,
        │                               network, python, binaries, dnsmasq, services, verify
        ├── templates/                  nftables, routing script, dnsmasq, units, configs
        ├── handlers/
        └── molecule/default/           Molecule scenario (Docker driver, Debian 12)
```

## Requirements

| Component | Version |
|---|---|
| Target host | Debian 12, systemd, root access |
| Control node | Python 3.12, Ansible 11 or newer |
| Tests | Docker (Docker Desktop on macOS works) |

## Quick start

### Lint and syntax check

```bash
cd ansible
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
ansible-lint roles/egress
ansible-playbook --syntax-check site.yml
```

Run `ansible-lint` from the `ansible/` directory. Running it from inside the role directory fails to resolve the role name.

### Molecule

```bash
cd ansible/roles/egress
molecule test
```

Molecule creates a Debian 12 container with systemd, applies the role with test values, and runs the verification playbook. The first run downloads the image.

### Deploy

```bash
cd ansible
ansible-playbook -i inventories/<environment>/hosts.yml site.yml
```

Create `inventories/<environment>/group_vars/all/vault.yml` from the example file and encrypt it with `ansible-vault`. Set the release version and SHA-256 values for the AdGuard VPN CLI release you deploy.

## Configuration

The most important variables. The full list, with comments, is in `roles/egress/defaults/main.yml`.

| Variable | Default | Purpose |
|---|---|---|
| `egress_adguard_version` | *(empty, required)* | AdGuard VPN CLI release tag to install |
| `egress_adguard_sha256` | from vault | Expected checksum of the release archive |
| `egress_fail_open_default` | `true` | Initial fail-open state; changed later at runtime |
| `egress_xray_enabled` | `false` | Enables the reserve Xray channel (release 2) |
| `egress_fixed_exit_enabled` | `false` | Enables the fixed-exit class (release 2) |
| `egress_corp_pools` | `[]` | Corporate client address pools |
| `egress_corp_nets` | `[]` | Corporate networks that always bypass the tunnel |
| `egress_dns_*_upstream` | — | Upstream resolvers for tunnel, domestic, and corporate zones |
| `egress_corp_zone` | — | Corporate DNS zone |
| `egress_wan_if` | `eth0` | Uplink interface |
| `egress_lan_ip` | — | Address on which dnsmasq serves clients |
| `egress_ui_enabled` | `true` | Installs the UI unit (listens on 127.0.0.1 only) |

Files that the admin UI writes (`direct-domains.conf`, `supervisor.yaml`, the fail-open state) are created once and then left alone. Re-running the playbook does not overwrite administrator changes.

## Testing

| Check | Where it runs |
|---|---|
| ansible-lint (production profile), syntax | CI on every push |
| Package install, rendered templates, `nft -c` on the ruleset, `dnsmasq --test`, unit files, idempotence | Molecule in CI |
| Real tunnel setup, routing through the tunnel, AdGuard login, Xray, RIPE update | Staging VM only |
| Failover timing, degradation thresholds, soak | Staging VM, with traffic shaping (`tc netem`) |

Molecule does not establish tunnels or reach external VPN providers. Those checks need a real host and are part of the acceptance plan.

## Security notes

- **Root for the core service.** The AdGuard VPN CLI requires root. The supervisor runs as root with `CAP_NET_ADMIN` and `CAP_NET_RAW` only, `ProtectSystem=strict`, `ProtectHome=yes`, `DevicePolicy=closed`, and write access only to its own directories.
- **Secrets** are kept in Ansible Vault. Nothing secret is stored in the repository. The state directory is `0750`, owned by the service user. The AdGuard CLI token file permissions are set by the CLI itself and are to be confirmed on the staging VM.
- **Admin UI** listens on `127.0.0.1` only. It is meant to sit behind a reverse proxy with TLS and single sign-on.
- **Release verification.** Downloads are pinned by SHA-256. Verification of the vendor's GPG signature is part of the design and is not yet implemented in the role.
- **No IPv6 on the forwarding path**, and DNS-over-TLS and known DoH endpoints are blocked, so client DNS cannot bypass the gateway's resolver.

## Roadmap

- [x] Role skeleton: packages, users, sysctl, routing, nftables, dnsmasq, systemd units
- [x] Molecule scenario and CI pipeline
- [ ] Pinned AdGuard VPN CLI release and checksums for the test environment
- [ ] GPG signature verification of vendor releases
- [ ] Vector configuration for the DNS query log
- [ ] Release 2: Xray reserve channel and fixed-exit class
- [ ] Application integration (supervisor and admin UI)

## License

Licensed under the [Apache License, Version 2.0](LICENSE).
