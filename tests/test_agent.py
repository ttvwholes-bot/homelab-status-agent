import json
import logging
import os
import subprocess
import types

import pytest

import homeoffice_agent as agent
from conftest import SECRET

U = "unavailable"


# ---------- token ----------

def test_read_token_ok_with_600(token_file):
    assert agent.read_token(str(token_file)) == SECRET


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o666])
def test_read_token_rejects_group_or_world_bits(token_file, mode):
    os.chmod(token_file, mode)
    with pytest.raises(agent.TokenError) as e:
        agent.read_token(str(token_file))
    assert "600" in str(e.value)
    assert SECRET not in str(e.value)


def test_read_token_missing(tmp_path):
    with pytest.raises(agent.TokenError):
        agent.read_token(str(tmp_path / "nope"))


def test_read_token_empty(tmp_path):
    p = tmp_path / "token"
    p.write_text("  \n")
    os.chmod(p, 0o600)
    with pytest.raises(agent.TokenError):
        agent.read_token(str(p))


# ---------- config ----------

def test_config_defaults(monkeypatch, tmp_path):
    for k in list(os.environ):
        if k.startswith("HOMEOFFICE_"):
            monkeypatch.delenv(k)
    monkeypatch.setenv("HOME", str(tmp_path))
    c = agent.load_config()
    assert c.url == "http://MAIN_PC:8790/api/heartbeat"
    assert c.interval == 15
    assert c.token_path == str(tmp_path / ".config/homeoffice/token")
    assert c.ollama_url == "http://localhost:11434"


def test_config_env_override(monkeypatch):
    monkeypatch.setenv("HOMEOFFICE_HOST", "192.168.1.50")
    monkeypatch.setenv("HOMEOFFICE_PORT", "9000")
    c = agent.load_config()
    assert c.url == "http://192.168.1.50:9000/api/heartbeat"


# ---------- GPU ----------

def runner_returning(stdout, rc=0):
    def run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, rc, stdout=stdout, stderr="")
    return run


def test_gpu_metrics_parsed():
    g = agent.gpu_metrics(run=runner_returning("37, 512, 6144\n"))
    assert g["gpu_util"] == 37
    assert g["gpu_mem"] == {"used_mib": 512, "total_mib": 6144, "percent": 8.3}


def test_gpu_missing_nvidia_smi_is_unavailable_not_zero():
    def run(cmd, **kw):
        raise FileNotFoundError("nvidia-smi")
    g = agent.gpu_metrics(run=run)
    assert g == {"gpu_util": U, "gpu_mem": U}


def test_gpu_nvidia_smi_fails_is_unavailable():
    g = agent.gpu_metrics(run=runner_returning("NVIDIA-SMI has failed", rc=9))
    assert g == {"gpu_util": U, "gpu_mem": U}


def test_gpu_timeout_is_unavailable():
    def run(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 5)
    assert agent.gpu_metrics(run=run) == {"gpu_util": U, "gpu_mem": U}


def test_gpu_na_fields_are_unavailable():
    g = agent.gpu_metrics(run=runner_returning("[N/A], 512, 6144\n"))
    assert g["gpu_util"] == U
    assert g["gpu_mem"]["used_mib"] == 512


# ---------- Ollama ----------

def test_ollama_models_from_tags(fake_server):
    fake_server.responses.append((200, {"models": [{"name": "llama3.2:3b"}, {"name": "qwen2.5:7b"}]}))
    m = agent.ollama_models(f"http://127.0.0.1:{fake_server.port}")
    assert m == ["llama3.2:3b", "qwen2.5:7b"]
    assert fake_server.requests[0][1] == "/api/tags"


def test_ollama_not_running_is_unavailable(free_port):
    assert agent.ollama_models(f"http://127.0.0.1:{free_port}") == U


def test_ollama_bad_json_is_unavailable(fake_server):
    fake_server.responses.append((200, "not json"))
    assert agent.ollama_models(f"http://127.0.0.1:{fake_server.port}") == U


def test_ollama_running_with_no_models_is_empty_list(fake_server):
    fake_server.responses.append((200, {"models": []}))
    assert agent.ollama_models(f"http://127.0.0.1:{fake_server.port}") == []


# ---------- CPU / RAM ----------

def test_cpu_ram_from_psutil():
    fake = types.SimpleNamespace(
        cpu_percent=lambda interval=None: 12.5,
        virtual_memory=lambda: types.SimpleNamespace(percent=41.0),
    )
    assert agent.cpu_ram(fake) == {"cpu": 12.5, "ram": 41.0}


def test_cpu_ram_without_psutil_is_unavailable():
    assert agent.cpu_ram(None) == {"cpu": U, "ram": U}


# ---------- payload ----------

def make_payload(gpu=None, ollama=None, cpu=None):
    return agent.build_payload(
        cpu or {"cpu": 12.5, "ram": 41.0},
        gpu or {"gpu_util": 3, "gpu_mem": {"used_mib": 512, "total_mib": 6144, "percent": 8.3}},
        ["llama3.2:3b"] if ollama is None else ollama,
    )


def test_payload_schema():
    p = make_payload()
    assert p["schema_version"] == 1
    assert p["source_id"] == "ubuntu_pc"
    assert set(p["metrics"]) == {"cpu", "ram", "gpu_util", "gpu_mem", "ollama_models"}
    assert p["observed_at"].endswith("Z")
    assert p["status"] == "ok"
    assert isinstance(p["summary"], str) and p["summary"]
    json.dumps(p)  # serialisable


def test_payload_degraded_when_gpu_missing_and_no_zero_shown():
    p = make_payload(gpu={"gpu_util": U, "gpu_mem": U})
    assert p["status"] == "degraded"
    assert p["metrics"]["gpu_util"] == U
    assert "GPU unavailable" in p["summary"]
    assert "GPU 0" not in p["summary"]


def test_payload_degraded_when_ollama_down():
    p = make_payload(ollama=U)
    assert p["status"] == "degraded"
    assert "Ollama unavailable" in p["summary"]


def test_payload_real_zero_gpu_is_kept_as_zero():
    p = make_payload(gpu={"gpu_util": 0, "gpu_mem": {"used_mib": 0, "total_mib": 6144, "percent": 0.0}})
    assert p["metrics"]["gpu_util"] == 0
    assert p["status"] == "ok"


# ---------- POST ----------

def test_post_sends_token_header_and_json(fake_server):
    url = f"http://127.0.0.1:{fake_server.port}/api/heartbeat"
    status = agent.post_heartbeat(url, SECRET, make_payload(), timeout=3)
    assert status == 200
    method, path, headers, body = fake_server.requests[0]
    assert (method, path) == ("POST", "/api/heartbeat")
    assert headers["X-Home-Office-Token"] == SECRET
    assert headers["Content-Type"] == "application/json"
    assert json.loads(body)["source_id"] == "ubuntu_pc"


def test_post_http_error_raises(fake_server):
    fake_server.responses.append((401, {"error": "bad token"}))
    url = f"http://127.0.0.1:{fake_server.port}/api/heartbeat"
    with pytest.raises(agent.SendError) as e:
        agent.post_heartbeat(url, SECRET, make_payload(), timeout=3)
    assert "401" in str(e.value)
    assert SECRET not in str(e.value)


# ---------- backoff ----------

def test_backoff_sequence():
    b = agent.Backoff(base=15, cap=300)
    assert b.next_delay(ok=True) == 15
    assert [b.next_delay(ok=False) for _ in range(7)] == [15, 30, 60, 120, 240, 300, 300]
    assert b.next_delay(ok=True) == 15


# ---------- run loop ----------

def loop_cfg(url, token_path, tmp_path):
    return agent.Config(url=url, token_path=str(token_path), interval=15,
                        ollama_url="http://127.0.0.1:1", timeout=2)


def fake_collect():
    return make_payload()


def test_run_loop_survives_errors_and_backs_off(fake_server, token_file, tmp_path, caplog):
    fake_server.responses += [(500, {}), (503, {}), (200, {})]
    sleeps = []
    cfg = loop_cfg(f"http://127.0.0.1:{fake_server.port}/api/heartbeat", token_file, tmp_path)
    caplog.set_level(logging.DEBUG)
    agent.run(cfg, collect=fake_collect, sleep=sleeps.append, iterations=4)
    assert len([r for r in fake_server.requests if r[0] == "POST"]) == 4
    # 2 failures -> 15, 30; success -> back to 15 (minus time spent, never negative)
    assert len(sleeps) == 4
    assert 0 <= sleeps[0] <= 15 and 15 < sleeps[1] <= 30 and sleeps[2] <= 15
    assert SECRET not in caplog.text


def test_run_loop_survives_connection_refused(free_port, token_file, tmp_path, caplog):
    sleeps = []
    cfg = loop_cfg(f"http://127.0.0.1:{free_port}/api/heartbeat", token_file, tmp_path)
    agent.run(cfg, collect=fake_collect, sleep=sleeps.append, iterations=3)
    assert len(sleeps) == 3 and sleeps[-1] > 30
    assert SECRET not in caplog.text


def test_run_loop_survives_bad_token_perms(fake_server, token_file, tmp_path, caplog):
    os.chmod(token_file, 0o644)
    sleeps = []
    cfg = loop_cfg(f"http://127.0.0.1:{fake_server.port}/api/heartbeat", token_file, tmp_path)
    agent.run(cfg, collect=fake_collect, sleep=sleeps.append, iterations=2)
    assert fake_server.requests == []  # never sends without a safe token
    assert "600" in caplog.text
    assert SECRET not in caplog.text


def test_run_loop_survives_collector_crash(fake_server, token_file, tmp_path):
    def boom():
        raise RuntimeError("collector broke")
    sleeps = []
    cfg = loop_cfg(f"http://127.0.0.1:{fake_server.port}/api/heartbeat", token_file, tmp_path)
    agent.run(cfg, collect=boom, sleep=sleeps.append, iterations=2)
    assert len(sleeps) == 2


# ---------- CLI ----------

def test_cli_print_outputs_payload(monkeypatch, capsys):
    monkeypatch.setattr(agent, "collect", fake_collect)
    assert agent.main(["--print"]) == 0
    assert json.loads(capsys.readouterr().out)["schema_version"] == 1


def test_cli_once_posts(fake_server, token_file, monkeypatch):
    monkeypatch.setattr(agent, "collect", fake_collect)
    monkeypatch.setenv("HOMEOFFICE_HOST", "127.0.0.1")
    monkeypatch.setenv("HOMEOFFICE_PORT", str(fake_server.port))
    monkeypatch.setenv("HOMEOFFICE_TOKEN_FILE", str(token_file))
    assert agent.main(["--once"]) == 0
    assert fake_server.requests[0][1] == "/api/heartbeat"


def test_cli_once_fails_cleanly_when_down(free_port, token_file, monkeypatch):
    monkeypatch.setattr(agent, "collect", fake_collect)
    monkeypatch.setenv("HOMEOFFICE_HOST", "127.0.0.1")
    monkeypatch.setenv("HOMEOFFICE_PORT", str(free_port))
    monkeypatch.setenv("HOMEOFFICE_TOKEN_FILE", str(token_file))
    assert agent.main(["--once"]) == 1
