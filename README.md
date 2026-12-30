# homelab-status-agent

Made by [Pixel Agent Office](https://pixel-agent-office.pages.dev): pixel art offices and live dashboards for AI agents and bots.

A tiny agent that sends a heartbeat from an Ubuntu box (CPU, RAM, NVIDIA GPU load and memory, installed Ollama models) to your own dashboard server every 15 seconds. Python, installer and systemd unit included. 43 tests.

> **Support this project:** if it saves you time, [buy me a coffee on Ko-fi](https://ko-fi.com/wholescode). Need a custom bot, data logger or dashboard? See [our website](https://pixel-agent-office.pages.dev) or [hire me on Fiverr](https://www.fiverr.com/wholescode/build-a-live-pixel-art-office-dashboard-for-your-ai-agents-or-bots).

```
POST http://MAIN_PC:8790/api/heartbeat
X-Home-Office-Token: <~/.config/homeoffice/token>
Content-Type: application/json

{"schema_version": 1, "source_id": "ubuntu_pc", "status": "ok",
 "observed_at": "2026-12-29T14:03:00Z",
 "metrics": {"cpu": 12.5, "ram": 41.0, "gpu_util": 3,
             "gpu_mem": {"used_mib": 512, "total_mib": 6144, "percent": 8.3},
             "ollama_models": ["llama3.2:3b"]},
 "summary": "CPU 12.5% | RAM 41% | GPU 3% | VRAM 512/6144 MiB | Ollama 1 model"}
```

- `status` is `ok` when every metric was read, `degraded` when any is `"unavailable"`.
- Missing data is always the string `"unavailable"`, never `0`
  (no `nvidia-smi`, driver error, `[N/A]` fields, Ollama not running, no psutil).
  A real 0 % GPU load is still sent as `0`.
- `ollama_models` lists installed models from `http://localhost:11434/api/tags`;
  `[]` means Ollama is running with no models.
- `observed_at` is UTC, ISO 8601.

## Install

```bash
sudo apt install python3-psutil          # CPU/RAM (only needs doing once)
bash install.sh --host <SERVER_IP>         # main PC's LAN IP or name; prompts for the token
```

Options: `--port N` (default 8790), `--token-stdin` (pipe the token in),
`--timer` (timer mode, see below), `--no-start` (copy files only),
`--uninstall` (removes the program and units, keeps your token/settings).

No sudo needed for the agent itself. It installs to:

| What | Where |
|---|---|
| Script | `~/.local/lib/homeoffice/homeoffice_agent.py` |
| Units | `~/.config/systemd/user/homeoffice-agent.{service,timer}`, `homeoffice-agent-once.service` |
| Settings | `~/.config/homeoffice/agent.env` (chmod 600) |
| Token | `~/.config/homeoffice/token` (chmod 600) |

`install.sh` also runs `loginctl enable-linger $USER` so the agent starts at
boot and keeps running after you log out.

Host name: `MAIN_PC` is the default, but a name with `_` often won't resolve
through DNS. Use your main PC's LAN IP (or add it to `/etc/hosts`).

## Settings (`agent.env` or environment)

| Variable | Default |
|---|---|
| `HOMEOFFICE_HOST` | `MAIN_PC` |
| `HOMEOFFICE_PORT` | `8790` |
| `HOMEOFFICE_URL` | full URL; overrides host/port |
| `HOMEOFFICE_TOKEN_FILE` | `~/.config/homeoffice/token` |
| `HOMEOFFICE_INTERVAL` | `15` seconds |
| `HOMEOFFICE_OLLAMA_URL` | `http://localhost:11434` |
| `HOMEOFFICE_TIMEOUT` | `5` seconds per POST |

## Token safety

- The agent refuses to send unless the token file has no group/other bits
  (`chmod 600`) and is owned by you. It logs the fix and keeps retrying.
- The token is re-read every cycle, so you can rotate it without a restart.
- The token is never logged, printed or put in error messages (tests check this).
- Proxies are bypassed: the heartbeat only goes straight to the LAN host.

## Why a long-running service, not a timer (default)

`homeoffice-agent.service` is `Type=simple` with `Restart=always`,
`RestartSec=5`, `StartLimitIntervalSec=0`. The script keeps its own 15 s
clock (it subtracts the time each cycle took), so the cadence stays at 15 s.

That beats a timer here because:
- **Backoff:** when your main PC is down it waits 15, 30, 60 … up to 300 s,
  then snaps back to 15 s on the first success. A timer would hammer every 15 s.
- **Accurate CPU %:** psutil measures CPU between two readings; a long-running
  process always has the previous reading. A fresh process every 15 s has to
  pause a second to measure.
- **Less churn:** one Python process instead of 5,760 starts a day.
- **Never dies:** every error is caught inside the loop; if Python itself
  crashes, systemd restarts it in 5 s.

Timer mode is still included (`bash install.sh --timer`):
`homeoffice-agent.timer` uses `OnUnitActiveSec=15s` and `AccuracySec=1s`
(the default accuracy is 1 minute, which would break the 15 s cadence) and
runs `homeoffice-agent-once.service` (`--once`, oneshot).

## Check it

```bash
journalctl --user -u homeoffice-agent.service -f    # live log
python3 ~/.local/lib/homeoffice/homeoffice_agent.py --print   # show payload, send nothing
python3 ~/.local/lib/homeoffice/homeoffice_agent.py --once    # send one; exit 0 = delivered
```

The log says "heartbeat delivered" on start and after each recovery, and a
warning on each failure, so it stays quiet when healthy.

## Tests

```bash
python3 -m pip install pytest psutil   # or apt install python3-pytest python3-psutil
python3 -m pytest -q                   # 43 tests
shellcheck install.sh
systemd-analyze verify --user systemd/*
```

Tests use a fake HTTP server, mocked `nvidia-smi`/psutil, a fake Ollama, and
fake `systemctl`/`loginctl` for `install.sh` (run against a throwaway `$HOME`).

MIT licence (see LICENSE).
