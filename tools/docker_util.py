"""Process helpers shared by the reference drivers (spec 011 R-7).

Stdlib only. Nothing here knows about a test type: `run_algorithm.py` and
`run_http.py` import it, and neither imports the other.
"""
import socket
import subprocess
import sys


def kill_container(name):
    """Stop a container whose `docker run` client was killed by a timeout."""
    try:
        subprocess.run(['docker', 'kill', name], capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        print(f'could not kill container {name}', file=sys.stderr)


def remove_container(name):
    """Kill and remove a container in any state, including created but never started
    (`docker kill` refuses those and `--rm` never fires for them), together with its
    anonymous volumes (`-v`). Named volumes are never removed by `-v`."""
    try:
        subprocess.run(['docker', 'rm', '-fv', name], capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        print(f'could not remove container {name}', file=sys.stderr)


def free_port():
    """A TCP port the OS reports as free on 127.0.0.1 right now."""
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def remove_network(name, attempts=10, delay=1.0):
    """Remove a network once its containers are gone; True when it no longer exists.

    `docker kill` returns before `--rm` has finished removing the container, so the
    first attempts can fail with "active endpoints".
    """
    import time
    for _ in range(attempts):
        try:
            done = subprocess.run(['docker', 'network', 'rm', name], capture_output=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            done = None
        if done is not None and (done.returncode == 0 or b'No such network' in (done.stderr or b'')
                                 or b'not found' in (done.stderr or b'')):
            return True
        time.sleep(delay)
    print(f'could not remove network {name}', file=sys.stderr)
    return False
