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


def test_wait_for_port_true_when_listening():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        assert docker_util.wait_for_port("127.0.0.1", s.getsockname()[1], timeout=2)


def test_wait_for_port_false_after_timeout():
    port = docker_util.free_port()
    assert docker_util.wait_for_port("127.0.0.1", port, timeout=0.3, interval=0.05) is False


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
