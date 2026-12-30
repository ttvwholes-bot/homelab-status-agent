import os
import stat
import subprocess

import pytest

from conftest import ROOT, SECRET

INSTALL = os.path.join(ROOT, "install.sh")


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    calls = tmp_path / "calls.log"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("systemctl", "loginctl"):
        f = bindir / name
        f.write_text(f'#!/bin/sh\necho "$(basename "$0") $*" >> {calls}\n')
        f.chmod(0o755)
    e = {k: v for k, v in os.environ.items() if not k.startswith(("HOMEOFFICE_", "XDG_"))}
    e.update(HOME=str(home), SYSTEMCTL=str(bindir / "systemctl"), LOGINCTL=str(bindir / "loginctl"), USER="bigdog")
    return home, calls, e


def sh(args, env, stdin=""):
    return subprocess.run(["bash", INSTALL, *args], input=stdin, env=env,
                          capture_output=True, text=True, timeout=30)


def mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


def test_install_with_token_and_host(env):
    home, calls, e = env
    r = sh(["--token-stdin", "--host", "192.168.1.50", "--no-start"], e, SECRET + "\n")
    assert r.returncode == 0, r.stderr
    cfg = home / ".config/homeoffice"
    assert mode(cfg) == 0o700
    assert (cfg / "token").read_text().strip() == SECRET
    assert mode(cfg / "token") == 0o600
    assert "HOMEOFFICE_HOST=192.168.1.50" in (cfg / "agent.env").read_text()
    agent = home / ".local/lib/homeoffice/homeoffice_agent.py"
    assert agent.exists() and os.access(agent, os.X_OK)
    units = home / ".config/systemd/user"
    for u in ["homeoffice-agent.service", "homeoffice-agent.timer",
              "homeoffice-agent-once.service"]:
        assert (units / u).exists()
    assert SECRET not in r.stdout + r.stderr
    assert not calls.exists()  # --no-start touches no systemd


def test_existing_token_is_fixed_to_600(env):
    home, _, e = env
    cfg = home / ".config/homeoffice"
    cfg.mkdir(parents=True)
    (cfg / "token").write_text(SECRET)
    os.chmod(cfg / "token", 0o644)
    r = sh(["--no-start"], e)
    assert r.returncode == 0, r.stderr
    assert mode(cfg / "token") == 0o600
    assert "HOMEOFFICE_HOST=MAIN_PC" in (cfg / "agent.env").read_text()


def test_missing_token_without_tty_warns_but_installs(env):
    home, _, e = env
    r = sh(["--no-start"], e)
    assert r.returncode == 0
    assert "token" in r.stderr.lower()
    assert not (home / ".config/homeoffice/token").exists()


def test_empty_token_on_stdin_fails(env):
    _, _, e = env
    r = sh(["--token-stdin", "--no-start"], e, "\n")
    assert r.returncode != 0


def test_existing_agent_env_kept_without_host_flag(env):
    home, _, e = env
    cfg = home / ".config/homeoffice"
    cfg.mkdir(parents=True)
    (cfg / "agent.env").write_text("HOMEOFFICE_HOST=10.0.0.9\n")
    sh(["--no-start"], e)
    assert "10.0.0.9" in (cfg / "agent.env").read_text()


def test_default_start_enables_long_running_service(env):
    _, calls, e = env
    r = sh(["--token-stdin"], e, SECRET)
    assert r.returncode == 0, r.stderr
    log = calls.read_text()
    assert "systemctl --user daemon-reload" in log
    assert "systemctl --user enable --now homeoffice-agent.service" in log
    assert "enable-linger bigdog" in log


def test_timer_mode_enables_timer(env):
    _, calls, e = env
    r = sh(["--timer", "--token-stdin"], e, SECRET)
    assert r.returncode == 0, r.stderr
    log = calls.read_text()
    assert "enable --now homeoffice-agent.timer" in log
    assert "enable --now homeoffice-agent.service" not in log


def test_uninstall_removes_program_keeps_token(env):
    home, calls, e = env
    sh(["--token-stdin"], e, SECRET)
    r = sh(["--uninstall"], e)
    assert r.returncode == 0, r.stderr
    assert not (home / ".local/lib/homeoffice").exists()
    assert not (home / ".config/systemd/user/homeoffice-agent.service").exists()
    assert (home / ".config/homeoffice/token").exists()
    assert "disable --now homeoffice-agent.service" in calls.read_text()


def test_unknown_option_fails(env):
    _, _, e = env
    assert sh(["--bogus"], e).returncode != 0
