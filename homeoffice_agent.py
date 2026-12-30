#!/usr/bin/env python3
"""Home Office status agent for the Ubuntu PC.

Every 15 s it sends a JSON heartbeat (CPU, RAM, GPU, Ollama models) to the
Home Office server on your main PC:

    POST http://<HOMEOFFICE_HOST>:<HOMEOFFICE_PORT>/api/heartbeat
    X-Home-Office-Token: <contents of ~/.config/homeoffice/token>

Missing data is reported as the string "unavailable", never as 0.
The token is never logged or printed.
"""
import argparse
import dataclasses
import datetime as _dt
import json
import logging
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

SCHEMA_VERSION = 1
SOURCE_ID = "ubuntu_pc"
U = "unavailable"

log = logging.getLogger("homeoffice-agent")

# No proxies: the Home Office server and Ollama are on the LAN / localhost.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class TokenError(Exception):
    """Token file missing, empty or not chmod 600. Never carries the token."""


class SendError(Exception):
    """Heartbeat could not be delivered. Never carries the token."""


# ---------------------------------------------------------------- config

@dataclasses.dataclass
class Config:
    url: str
    token_path: str
    interval: float = 15
    ollama_url: str = "http://localhost:11434"
    timeout: float = 5


def _read_env_file(path):
    """KEY=VALUE lines (same file systemd's EnvironmentFile= reads)."""
    out = {}
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


def load_config():
    home = os.path.expanduser("~")
    cfg_dir = os.path.join(home, ".config", "homeoffice")
    env = _read_env_file(os.path.join(cfg_dir, "agent.env"))
    env.update({k: v for k, v in os.environ.items() if k.startswith("HOMEOFFICE_")})

    host = env.get("HOMEOFFICE_HOST", "MAIN_PC")
    port = env.get("HOMEOFFICE_PORT", "8790")
    url = env.get("HOMEOFFICE_URL") or f"http://{host}:{port}/api/heartbeat"
    return Config(
        url=url,
        token_path=env.get("HOMEOFFICE_TOKEN_FILE", os.path.join(cfg_dir, "token")),
        interval=float(env.get("HOMEOFFICE_INTERVAL", 15)),
        ollama_url=env.get("HOMEOFFICE_OLLAMA_URL", "http://localhost:11434").rstrip("/"),
        timeout=float(env.get("HOMEOFFICE_TIMEOUT", 5)),
    )


# ---------------------------------------------------------------- token

def read_token(path):
    try:
        st = os.stat(path)
    except FileNotFoundError:
        raise TokenError(f"token file not found: {path} (create it and chmod 600)") from None
    except OSError as e:
        raise TokenError(f"cannot read token file {path}: {e.strerror}") from None
    if st.st_mode & 0o077:
        raise TokenError(
            f"token file {path} is mode {oct(st.st_mode & 0o777)}; it must be chmod 600 "
            f"(run: chmod 600 {path})")
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        raise TokenError(f"token file {path} must be owned by the user running the agent")
    with open(path) as f:
        token = f.read().strip()
    if not token:
        raise TokenError(f"token file {path} is empty")
    return token


# ---------------------------------------------------------------- metrics

def _num(text):
    text = text.strip()
    try:
        v = float(text)
    except ValueError:
        return U  # "[N/A]", "[Not Supported]", ...
    return int(v) if v.is_integer() else v


def gpu_metrics(run=subprocess.run):
    cmd = ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total",
           "--format=csv,noheader,nounits"]
    none = {"gpu_util": U, "gpu_mem": U}
    try:
        r = run(cmd, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return none
    if r.returncode != 0 or not r.stdout.strip():
        return none
    parts = r.stdout.strip().splitlines()[0].split(",")
    if len(parts) != 3:
        return none
    util, used, total = (_num(p) for p in parts)
    if used == U and total == U:
        mem = U
    else:
        pct = round(used / total * 100, 1) if U not in (used, total) and total else U
        mem = {"used_mib": used, "total_mib": total, "percent": pct}
    return {"gpu_util": util, "gpu_mem": mem}


def ollama_models(base_url, timeout=2):
    """Installed model names from Ollama's /api/tags, or "unavailable"."""
    try:
        with _OPENER.open(base_url + "/api/tags", timeout=timeout) as resp:
            data = json.loads(resp.read().decode())
        return [m["name"] for m in data.get("models", [])]
    except Exception:  # not running, bad JSON, odd shape: all mean unavailable
        return U


def cpu_ram(ps):
    if ps is None:
        return {"cpu": U, "ram": U}
    out = {}
    try:
        out["cpu"] = ps.cpu_percent(interval=None)
    except Exception:
        out["cpu"] = U
    try:
        out["ram"] = ps.virtual_memory().percent
    except Exception:
        out["ram"] = U
    return out


def _has_unavailable(v):
    if v == U:
        return True
    if isinstance(v, dict):
        return any(_has_unavailable(x) for x in v.values())
    return False


def _pct(v):
    return U if v == U else f"{v:g}%"


def build_payload(cr, gpu, models):
    metrics = {"cpu": cr["cpu"], "ram": cr["ram"],
               "gpu_util": gpu["gpu_util"], "gpu_mem": gpu["gpu_mem"],
               "ollama_models": models}
    mem = gpu["gpu_mem"]
    if mem == U or U in (mem.get("used_mib"), mem.get("total_mib")):
        vram = "VRAM unavailable"
    else:
        vram = f"VRAM {mem['used_mib']:g}/{mem['total_mib']:g} MiB"
    if models == U:
        oll = "Ollama unavailable"
    else:
        oll = f"Ollama {len(models)} model{'s' if len(models) != 1 else ''}"
    summary = " | ".join([
        f"CPU {_pct(metrics['cpu'])}", f"RAM {_pct(metrics['ram'])}",
        f"GPU {_pct(metrics['gpu_util'])}", vram, oll,
    ])
    return {
        "schema_version": SCHEMA_VERSION,
        "source_id": SOURCE_ID,
        "status": "degraded" if _has_unavailable(metrics) else "ok",
        "observed_at": _dt.datetime.now(_dt.timezone.utc)
                         .isoformat(timespec="seconds").replace("+00:00", "Z"),
        "metrics": metrics,
        "summary": summary,
    }


try:
    import psutil as _psutil
except ImportError:  # agent still runs; CPU/RAM show "unavailable"
    _psutil = None

_OLLAMA_URL = "http://localhost:11434"


def collect():
    return build_payload(cpu_ram(_psutil), gpu_metrics(), ollama_models(_OLLAMA_URL))


# ---------------------------------------------------------------- send

def post_heartbeat(url, token, payload, timeout=5):
    body = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json",
        "X-Home-Office-Token": token,
        "User-Agent": "homeoffice-agent/1",
    })
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        raise SendError(f"server answered HTTP {e.code}") from None
    except urllib.error.URLError as e:
        raise SendError(f"cannot reach {url}: {e.reason}") from None
    except (OSError, ValueError) as e:
        raise SendError(f"cannot reach {url}: {type(e).__name__}") from None


class Backoff:
    """Normal cadence on success; 15, 30, 60 ... up to cap after failures."""

    def __init__(self, base=15, cap=300):
        self.base, self.cap, self.fails = base, cap, 0

    def next_delay(self, ok):
        if ok:
            self.fails = 0
            return self.base
        self.fails += 1
        return min(self.cap, self.base * 2 ** (self.fails - 1))


# ---------------------------------------------------------------- loop

def run(cfg, collect=None, sleep=time.sleep, iterations=None, clock=time.monotonic):
    collect = collect or globals()["collect"]
    backoff = Backoff(base=cfg.interval, cap=max(300, cfg.interval))
    was_ok = None
    n = 0
    while iterations is None or n < iterations:
        n += 1
        started = clock()
        ok = False
        try:
            token = read_token(cfg.token_path)
            payload = collect()
            post_heartbeat(cfg.url, token, payload, timeout=cfg.timeout)
            ok = True
            if was_ok is not True:
                log.info("heartbeat delivered to %s (%s)", cfg.url, payload["summary"])
        except (TokenError, SendError) as e:
            log.warning("%s", e)
        except Exception as e:  # never crash the loop
            log.error("unexpected %s: %s", type(e).__name__, e)
        was_ok = ok
        delay = backoff.next_delay(ok)
        if not ok:
            log.warning("retrying in %ss", f"{delay:g}")
        sleep(max(0.0, delay - (clock() - started)))


def main(argv=None):
    global _OLLAMA_URL
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--once", action="store_true", help="send one heartbeat and exit (0 = delivered)")
    g.add_argument("--print", action="store_true", help="print the payload, send nothing")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(levelname)s %(message)s")
    cfg = load_config()
    _OLLAMA_URL = cfg.ollama_url
    if _psutil is not None:
        _psutil.cpu_percent(interval=None)  # prime: first reading is meaningless
    if args.print or args.once:
        if _psutil is not None and collect.__module__ == __name__:
            time.sleep(1)
        payload = collect()
        if args.print:
            print(json.dumps(payload, indent=2))
            return 0
        try:
            post_heartbeat(cfg.url, read_token(cfg.token_path), payload, timeout=cfg.timeout)
        except (TokenError, SendError) as e:
            log.error("%s", e)
            return 1
        log.info("heartbeat delivered to %s", cfg.url)
        return 0
    log.info("sending heartbeats to %s every %ss", cfg.url, f"{cfg.interval:g}")
    try:
        run(cfg)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
