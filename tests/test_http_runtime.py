import json
import pathlib
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import http_runtime as rt  # noqa: E402


def _opt(cmd, flag):
    return cmd[cmd.index(flag) + 1]


def _all(cmd, flag):
    return [cmd[i + 1] for i, a in enumerate(cmd) if a == flag]


LIMITS = rt.Limits("512m", 1.5, 200)
SERVICE = rt.service_args("bench-http-x", "img:local", "bench-http-net-x", LIMITS)
FORWARDER = rt.forwarder_create_args("bench-http-x-fwd", 41234, 8080)


# --- limits ---

def test_default_limits():
    d = rt.Limits()
    assert (d.memory, d.cpus, d.pids) == ("1g", 2.0, 512)


@pytest.mark.parametrize("kwargs", [
    {"memory": "lots"}, {"memory": "0"}, {"memory": "-1g"}, {"memory": "1g "}, {"memory": "1g\n"},
    {"memory": "1 g"}, {"memory": ""}, {"memory": "1gb"},
    {"cpus": 0}, {"cpus": -1}, {"cpus": float("nan")}, {"cpus": float("inf")}, {"cpus": True},
    {"cpus": "2"}, {"pids": 0}, {"pids": -5}, {"pids": 1.5}, {"pids": True}, {"pids": "9"},
])
def test_invalid_limits_are_rejected(kwargs):
    with pytest.raises(ValueError):
        rt.Limits(**kwargs)


# --- the service container: untrusted catalog code ---

def test_service_is_on_the_internal_network_only_and_publishes_nothing():
    assert _opt(SERVICE, "--network") == "bench-http-net-x"
    assert _all(SERVICE, "--network") == ["bench-http-net-x"]
    for flag in ("-p", "--publish", "-P", "--publish-all", "--expose", "--add-host", "--dns"):
        assert flag not in SERVICE
    assert _opt(SERVICE, "--network-alias") == "service"
    assert SERVICE[-1] == "img:local" and SERVICE[:3] == ["docker", "run", "-d"]


def test_service_has_no_capabilities_no_new_privileges_and_a_read_only_root():
    assert _all(SERVICE, "--cap-drop") == ["ALL"] and "--cap-add" not in SERVICE
    assert _all(SERVICE, "--security-opt") == ["no-new-privileges"]
    assert "--read-only" in SERVICE
    for flag in ("--privileged", "--pid", "--ipc", "--userns", "--device", "--volume", "-v", "--mount"):
        assert flag not in SERVICE


def test_service_tmpfs_is_bounded_and_nosuid():
    mounts = _all(SERVICE, "--tmpfs")
    assert [m.split(":")[0] for m in mounts] == ["/tmp", "/var/tmp", "/run"]
    for m in mounts:
        options = m.split(":")[1].split(",")
        assert "nosuid" in options and "nodev" in options
        assert any(o.startswith("size=") for o in options)


def test_service_tmp_allows_exec_explicitly_because_docker_defaults_to_noexec():
    # spec 013 R-6: JIT runtimes need executable memory from /tmp; Docker's --tmpfs is noexec
    mounts = dict(m.split(":", 1) for m in _all(SERVICE, "--tmpfs"))
    assert "exec" in mounts["/tmp"].split(",") and "exec" in mounts["/var/tmp"].split(",")
    assert "noexec" in mounts["/run"].split(",")


def test_service_has_memory_swap_cpu_and_pid_limits():
    assert _opt(SERVICE, "--memory") == "512m"
    assert _opt(SERVICE, "--memory-swap") == "512m"  # no swap on top of the limit
    assert _opt(SERVICE, "--cpus") == "1.5"
    assert _opt(SERVICE, "--pids-limit") == "200"


def test_network_is_internal_and_its_bridge_has_no_host_address():
    cmd = rt.network_create_args("n")
    assert cmd == ["docker", "network", "create", "--internal",
                   "-o", "com.docker.network.bridge.inhibit_ipv4=true", "n"]
    assert "--ipv6" not in cmd


def test_pull_and_inspect_commands():
    assert rt.pull_args("python:3.12") == ["docker", "pull", "-q", "python:3.12"]
    assert rt.image_present_args("python:3.12")[:3] == ["docker", "image", "inspect"]


# --- the forwarder: BT's code, the only way in ---

def test_forwarder_publishes_on_loopback_only_and_reaches_the_service_alias():
    assert _opt(FORWARDER, "-p") == "127.0.0.1:41234:8080"
    assert _all(FORWARDER, "-p") == ["127.0.0.1:41234:8080"]
    assert FORWARDER[-5:] == ["python3", "/forward.py", "8080", "service", "8080"]
    assert _opt(FORWARDER, "--network") == "bridge"
    assert _opt(FORWARDER, "--user") == "65534:65534"


def test_forwarder_is_hardened_and_mounts_only_the_script_read_only():
    assert _all(FORWARDER, "--cap-drop") == ["ALL"] and _all(FORWARDER, "--security-opt") == ["no-new-privileges"]
    assert "--read-only" in FORWARDER
    assert _opt(FORWARDER, "--memory") == _opt(FORWARDER, "--memory-swap") == "64m"
    assert _opt(FORWARDER, "--cpus") == "0.5" and _opt(FORWARDER, "--pids-limit") == "64"
    volumes = _all(FORWARDER, "-v")
    assert volumes == [f"{rt.FORWARD_SCRIPT}:/forward.py:ro"]
    assert pathlib.Path(rt.FORWARD_SCRIPT) == ROOT / "tools" / "http_forward.py"
    assert "docker.sock" not in " ".join(FORWARDER)
    assert "--rm" in FORWARDER


def test_forwarder_image_is_a_tagged_stock_python_image():
    assert rt.FORWARDER_IMAGE == "python:3.12.11-slim-bookworm"
    assert rt.FORWARDER_IMAGE in FORWARDER
    custom = rt.forwarder_create_args("n", 1, 2, "python:3.13-slim")
    assert "python:3.13-slim" in custom and rt.FORWARDER_IMAGE not in custom


def test_connect_and_start_commands():
    assert rt.network_connect_args("net", "c") == ["docker", "network", "connect", "net", "c"]
    assert rt.start_args("c") == ["docker", "start", "c"]


# --- tools/http_forward.py, the process in the forwarder ---

class _Echo(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        body = b"hello through the forwarder"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_listening(port, proc=None):
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return
        except OSError:
            time.sleep(0.05)
    raise AssertionError("forwarder never listened")


def _get(port, path="/"):
    with socket.create_connection(("127.0.0.1", port), timeout=3) as s:
        s.sendall(f"GET {path} HTTP/1.0\r\nHost: x\r\n\r\n".encode())
        data = b""
        while chunk := s.recv(65536):
            data += chunk
    return data


@pytest.fixture
def forwarder():
    procs = []

    def start(target_port):
        listen = _free_port()
        proc = subprocess.Popen([sys.executable, str(ROOT / "tools" / "http_forward.py"),
                                 str(listen), "127.0.0.1", str(target_port)],
                                stderr=subprocess.PIPE)
        procs.append(proc)
        _wait_listening(listen)
        return listen
    yield start
    for p in procs:
        p.kill()
        p.wait()
        p.stderr.close()


def test_forwarder_copies_a_request_and_a_response(forwarder):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Echo)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        data = _get(forwarder(server.server_address[1]))
        assert data.startswith(b"HTTP/1.0 200") and data.endswith(b"hello through the forwarder")
    finally:
        server.shutdown()
        server.server_close()


def test_forwarder_closes_the_connection_while_the_service_is_not_up(forwarder):
    closed = _free_port()  # nothing listens here
    assert _get(forwarder(closed)) == b""  # accepted, then closed: the verifier retries


def test_forwarder_rejects_bad_arguments():
    script = str(ROOT / "tools" / "http_forward.py")
    for argv in ([], ["1", "h"], ["x", "h", "1"], ["0", "h", "1"], ["1", "h", "70000"]):
        done = subprocess.run([sys.executable, script, *argv], capture_output=True, text=True, timeout=10)
        assert done.returncode == 2 and done.stderr, argv


def test_the_policy_is_serializable_for_debugging():
    json.dumps({"service": SERVICE, "forwarder": FORWARDER})
