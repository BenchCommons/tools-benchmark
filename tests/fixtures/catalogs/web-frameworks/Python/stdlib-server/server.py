"""Fixture web implementation: json and plaintext on port 8080 (stdlib only).

SERVER_MODE=wrong serves a wrong body. SERVER_MODE=volume serves the right body only if the declared VOLUME /data
is a bounded tmpfs (spec 013 R-10). SERVER_MODE=probe serves the right body only
when the container runs under the isolation policy of spec 013 (no capabilities,
no new privileges, read-only root, memory, CPU and pid limits, no route out, no
outbound connection or DNS). `python3 server.py --probe` prints the failing checks
as JSON and exits, which the tests use as a control on an unisolated container.
"""
import json
import os
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODE = os.environ.get("SERVER_MODE")
WRONG = MODE == "wrong"


def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


def _status_field(name):
    for line in (_read("/proc/self/status") or "").splitlines():
        if line.startswith(name + ":"):
            return line.split(":", 1)[1].strip()
    return None


def _writable(path):
    try:
        with open(path, "w") as f:
            f.write("x")
        os.remove(path)
        return True
    except OSError:
        return False


def _limited(*paths, at_most=2 ** 60):
    """True when one of the cgroup files holds a number no larger than `at_most`
    (cgroup v2 prints `max` for no limit)."""
    for path in paths:
        value = (_read(path) or "").split()
        if value and value[0] != "max" and value[0].isdigit() and int(value[0]) <= at_most:
            return True
    return False


def _outbound():
    """True if this container can open a connection or resolve a name."""
    try:
        socket.create_connection(("1.1.1.1", 80), timeout=2).close()
        return True
    except OSError:
        pass
    try:
        socket.gethostbyname("example.com")
        return True
    except OSError:
        return False


def _has_default_route():
    for line in (_read("/proc/net/route") or "").splitlines()[1:]:
        fields = line.split()
        if len(fields) > 7 and fields[1] == "00000000" and fields[7] == "00000000":
            return True
    return False


def probe():
    """Names of the isolation checks that fail here (empty list: fully isolated)."""
    failing = []
    if int(_status_field("CapEff") or "1", 16) != 0:
        failing.append("capabilities")
    if _status_field("NoNewPrivs") != "1":
        failing.append("no-new-privileges")
    if _writable("/probe-root-write"):
        failing.append("root-not-read-only")
    if not _writable("/tmp/probe-tmp-write"):
        failing.append("tmp-not-writable")
    if not _limited("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        failing.append("memory-limit")
    # some hosts give every container a large default pids limit, so require one that
    # only an explicit --pids-limit gives (the policy default is 512)
    if not _limited("/sys/fs/cgroup/pids.max", "/sys/fs/cgroup/pids/pids.max", at_most=1024):
        failing.append("pids-limit")
    if not _limited("/sys/fs/cgroup/cpu.max"):
        failing.append("cpu-limit")
    if _has_default_route():
        failing.append("default-route")
    if _outbound():
        failing.append("outbound-network")
    return failing


def volume_check():
    """spec 013 R-10: the declared VOLUME /data must be a bounded tmpfs, the root read-only."""
    mounts = {}
    for line in (_read("/proc/self/mounts") or "").splitlines():
        fields = line.split()
        if len(fields) >= 4:
            mounts[fields[1]] = (fields[2], fields[3])
    fstype, options = mounts.get("/data", (None, ""))
    size = next((o for o in options.split(",") if o.startswith("size=")), None)
    overflow = True
    try:
        with open("/data/fill", "wb") as f:
            for _ in range(80):  # 80 MiB, more than the 64 MiB bound
                f.write(b"\0" * (1 << 20))
                f.flush()
    except OSError:
        overflow = False
    finally:
        try:
            os.remove("/data/fill")
        except OSError:
            pass
    ok = fstype == "tmpfs" and size is not None and not overflow and not _writable("/probe-root-write")
    return {"ok": ok, "fstype": fstype, "size": size, "overflow": overflow}


_PROBED = None


def _message():
    global _PROBED
    if WRONG:
        return "Hello, Moon!"
    if MODE == "volume":
        check = volume_check()
        return "Hello, World!" if check["ok"] else "volume not bounded: " + json.dumps(check)
    if MODE == "probe":
        if _PROBED is None:
            _PROBED = probe()
        return "Hello, World!" if not _PROBED else "not isolated: " + ",".join(_PROBED)
    return "Hello, World!"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/json":
            body = json.dumps({"message": _message()}).encode()
            ctype = "application/json"
        elif self.path == "/plaintext":
            body, ctype = b"Hello, World!", "text/plain"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    if "--probe" in sys.argv:
        print(json.dumps(probe()))
    elif "--volume-check" in sys.argv:
        print(json.dumps(volume_check()))
    else:
        ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
