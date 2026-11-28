"""Process helpers shared by the reference drivers (spec 011 R-7).

Stdlib only. Nothing here knows about a test type: `run_algorithm.py` and
`run_http.py` import it, and neither imports the other.
"""
import socket
import subprocess
import sys
import time


def kill_container(name):
    """Stop a container whose `docker run` client was killed by a timeout."""
    try:
        subprocess.run(['docker', 'kill', name], capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        print(f'could not kill container {name}', file=sys.stderr)


def free_port():
    """A TCP port the OS reports as free on 127.0.0.1 right now."""
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def wait_for_port(host, port, timeout, interval=0.25):
    """True once `host:port` accepts a connection, False after `timeout` seconds."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            with socket.create_connection((host, port), timeout=1):
                return True
        except OSError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(interval)
