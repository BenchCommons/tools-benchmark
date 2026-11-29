import pathlib
import socket
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import docker_util  # noqa: E402


def test_free_port_is_bindable():
    port = docker_util.free_port()
    with socket.socket() as s:
        s.bind(("127.0.0.1", port))


def test_kill_container_runs_docker_kill_with_the_name(monkeypatch):
    calls = []
    monkeypatch.setattr(docker_util.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    docker_util.kill_container("bench-http-abc")
    assert calls == [["docker", "kill", "bench-http-abc"]]


def test_kill_container_swallows_timeouts(monkeypatch, capsys):
    def boom(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 30)
    monkeypatch.setattr(docker_util.subprocess, "run", boom)
    docker_util.kill_container("x")
    assert "could not kill container x" in capsys.readouterr().err


def test_remove_network_succeeds_first_time(monkeypatch):
    calls = []
    monkeypatch.setattr(docker_util.subprocess, "run",
                        lambda cmd, **kw: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0, b"", b""))
    assert docker_util.remove_network("bench-http-net-x") is True
    assert calls == [["docker", "network", "rm", "bench-http-net-x"]]


def test_remove_network_retries_while_containers_are_still_going_away(monkeypatch):
    results = iter([1, 1, 0])
    calls = []

    def fake(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, next(results), b"", b"network has active endpoints")
    monkeypatch.setattr(docker_util.subprocess, "run", fake)
    monkeypatch.setattr("time.sleep", lambda s: None)
    assert docker_util.remove_network("n", attempts=5) is True and len(calls) == 3


def test_remove_network_gives_up_and_says_so(monkeypatch, capsys):
    monkeypatch.setattr(docker_util.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, b"", b"active endpoints"))
    monkeypatch.setattr("time.sleep", lambda s: None)
    assert docker_util.remove_network("n", attempts=3) is False
    assert "could not remove network n" in capsys.readouterr().err


def test_remove_network_treats_a_missing_network_as_done(monkeypatch):
    monkeypatch.setattr(docker_util.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 1, b"", b"Error response from daemon: network n not found"))
    assert docker_util.remove_network("n") is True


def test_remove_network_survives_a_timeout(monkeypatch, capsys):
    def boom(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 30)
    monkeypatch.setattr(docker_util.subprocess, "run", boom)
    monkeypatch.setattr("time.sleep", lambda s: None)
    assert docker_util.remove_network("n", attempts=2) is False


def test_remove_container_uses_rm_force_so_a_created_container_goes_too(monkeypatch):
    calls = []
    monkeypatch.setattr(docker_util.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    docker_util.remove_container("bench-http-x-fwd")
    assert calls == [["docker", "rm", "-fv", "bench-http-x-fwd"]]  # -v: its anonymous volumes too


def test_remove_container_swallows_timeouts(monkeypatch, capsys):
    def boom(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 30)
    monkeypatch.setattr(docker_util.subprocess, "run", boom)
    docker_util.remove_container("x")
    assert "could not remove container x" in capsys.readouterr().err
