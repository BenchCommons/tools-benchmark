"""Runtime policy of the `http` containers (spec 013). Python 3 standard library only.

Pure functions: they build `docker` argument lists and decide nothing about when
to run them, so tests can assert the policy without Docker.

Two containers per cell:

* the **service**, the catalog's image, which is untrusted code. It sits alone on
  an internal Docker network (no route out, no DNS out, no host-side bridge
  address), publishes nothing,
  drops every capability, cannot gain privileges, has a read-only root file
  system with small tmpfs mounts and memory, CPU and pid limits;
* the **forwarder**, `tools/http_forward.py` in a stock Python image, which is BT's
  code. It is on the default bridge so that Docker can publish its port on
  127.0.0.1, and on the internal network so that it can reach the service. It
  forwards one port to the service and nothing else, and gets the same hardening.

Only the host verifier can open the published port, and the service cannot start
a connection to anything but the forwarder's side of the internal network (the
bridge has no host-side address, so host services are not reachable either).
"""
import math
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
FORWARD_SCRIPT = os.path.join(HERE, 'http_forward.py')
FORWARDER_IMAGE = 'python:3.12.11-slim-bookworm'
SERVICE_ALIAS = 'service'

DEFAULT_MEMORY = '1g'
DEFAULT_CPUS = 2.0
DEFAULT_PIDS = 512

# What the service gets to write to: nothing on the root file system, a bounded
# tmpfs on the places servers usually need. `exec` is allowed because runtimes
# with a JIT (Node, JVM) map executable memory from /tmp; `nosuid` stays.
# Docker's --tmpfs is noexec unless `exec` is given, so it is given here explicitly.
SERVICE_TMPFS = ('/tmp:rw,exec,nosuid,nodev,size=64m', '/var/tmp:rw,exec,nosuid,nodev,size=64m',
                 '/run:rw,noexec,nosuid,nodev,size=16m')
FORWARDER_TMPFS = ('/tmp:rw,noexec,nosuid,nodev,size=8m',)
FORWARDER_MEMORY = '64m'
FORWARDER_CPUS = 0.5
FORWARDER_PIDS = 64

MEMORY_RE = re.compile(r'[1-9][0-9]*[bkmg]?')


class Limits:
    """Validated resource limits of the service container."""

    def __init__(self, memory=DEFAULT_MEMORY, cpus=DEFAULT_CPUS, pids=DEFAULT_PIDS):
        if not MEMORY_RE.fullmatch(str(memory)):
            raise ValueError(f'memory must look like 512m or 1g, got {memory!r}')
        if isinstance(cpus, bool) or not isinstance(cpus, (int, float)) \
                or not math.isfinite(cpus) or cpus <= 0:
            raise ValueError(f'cpus must be a finite positive number, got {cpus!r}')
        if isinstance(pids, bool) or not isinstance(pids, int) or pids <= 0:
            raise ValueError(f'pids must be a positive integer, got {pids!r}')
        self.memory, self.cpus, self.pids = str(memory), float(cpus), pids


def hardening(memory, cpus, pids, tmpfs):
    """The options shared by both containers: no capabilities, no privilege gain,
    read-only root, tmpfs only where listed, bounded memory (swap included), CPU and pids."""
    args = ['--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--read-only']
    for mount in tmpfs:
        args += ['--tmpfs', mount]
    return args + ['--memory', memory, '--memory-swap', memory,
                   '--cpus', f'{cpus:g}', '--pids-limit', str(pids)]


def network_create_args(network):
    """An internal bridge network whose bridge has no host-side IPv4 address.

    `--internal` removes the route out, but on Linux the bridge still has the
    network's gateway address in the host's namespace, so anything the host
    listens on at 0.0.0.0 would be reachable at that address. `inhibit_ipv4`
    gives the bridge no address: containers on the network reach each other
    and nothing else. IPv6 is not enabled on it.
    """
    return ['docker', 'network', 'create', '--internal',
            '-o', 'com.docker.network.bridge.inhibit_ipv4=true', network]


def service_args(name, image, network, limits):
    """`docker run` for the catalog image: internal network only, nothing published."""
    return (['docker', 'run', '-d', '--rm', '--name', name,
             '--network', network, '--network-alias', SERVICE_ALIAS]
            + hardening(limits.memory, limits.cpus, limits.pids, SERVICE_TMPFS) + [image])


def forwarder_create_args(name, host_port, port, forwarder_image=FORWARDER_IMAGE):
    """`docker create` for the forwarder, on the default bridge, publishing
    127.0.0.1:<host_port> -> <port>. The internal network is attached afterwards."""
    return (['docker', 'create', '--rm', '--name', name, '--network', 'bridge',
             '-p', f'127.0.0.1:{host_port}:{port}', '--user', '65534:65534']
            + hardening(FORWARDER_MEMORY, FORWARDER_CPUS, FORWARDER_PIDS, FORWARDER_TMPFS)
            + ['-v', f'{FORWARD_SCRIPT}:/forward.py:ro', forwarder_image,
               'python3', '/forward.py', str(port), SERVICE_ALIAS, str(port)])


def network_connect_args(network, container):
    return ['docker', 'network', 'connect', network, container]


def start_args(container):
    return ['docker', 'start', container]


def pull_args(image):
    """Make sure the forwarder image is present before anything is started."""
    return ['docker', 'pull', '-q', image]


def image_present_args(image):
    return ['docker', 'image', 'inspect', '--format', '{{.Id}}', image]
