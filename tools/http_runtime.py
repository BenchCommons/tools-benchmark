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
import json
import math
import os
import posixpath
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


# A Dockerfile `VOLUME` makes Docker create a disk-backed anonymous volume at run
# time, which is writable although the root is read-only and is not bounded by any
# tmpfs size. Each declared volume is therefore covered by a tmpfs of its own (a
# mount at the same path replaces the volume, so none is created). tmpfs pages are
# charged to the container's memory cgroup, so all tmpfs together stay under
# --memory; the count and per-volume size bound them further.
VOLUME_TMPFS_OPTIONS = 'rw,noexec,nosuid,nodev,size=64m'
MAX_VOLUMES = 8
_VOLUME_PATH_RE = re.compile(r'/[A-Za-z0-9._/-]+')


# Destinations a tmpfs must never cover: kernel and device file systems, and the files
# Docker itself manages in every container.
SYSTEM_DESTINATIONS = ('/proc', '/sys', '/dev')
DOCKER_MANAGED_FILES = ('/etc/hosts', '/etc/hostname', '/etc/resolv.conf')


def volume_path_problem(path):
    """Why `path` cannot be a declared volume (one rule for every image), or None.

    A plain absolute POSIX path: letters, digits, `.`, `_`, `-` and `/`, starting
    with exactly one `/`, no empty, `.` or `..` segment, not `/`, not under
    /proc, /sys or /dev, not a file Docker manages. This also keeps `,` and `:`
    out of the `--tmpfs <path>:<options>` argument.
    """
    if not isinstance(path, str) or not _VOLUME_PATH_RE.fullmatch(path):
        return 'only letters, digits, ".", "_", "-" and "/" in an absolute path'
    if path.startswith('//'):
        return 'a leading double slash is not a plain absolute path'
    segments = path.rstrip('/').split('/')[1:]
    if not segments or any(s in ('', '.', '..') for s in segments):
        return 'no empty, "." or ".." segment, and not "/"'
    normal = posixpath.normpath(path)
    for system in SYSTEM_DESTINATIONS:
        if normal == system or normal.startswith(system + '/'):
            return f'{system} is a system file system'
    if normal in DOCKER_MANAGED_FILES:
        return f'{normal} is managed by Docker'
    return None


def image_volumes_args(image):
    return ['docker', 'image', 'inspect', '--format', '{{json .Config.Volumes}}', image]


def parse_volumes(output):
    """Declared volume paths of an image from `image_volumes_args` output, or ValueError.

    Fail closed: anything that is not a JSON object of plain absolute paths is refused,
    because the paths go into `--tmpfs <path>:<options>` arguments.
    """
    text = (output or '').strip()
    if text in ('', 'null'):
        return []
    try:
        volumes = json.loads(text)
    except ValueError:
        raise ValueError(f'cannot read the image volumes: {text[:80]!r}') from None
    if not isinstance(volumes, dict):
        raise ValueError(f'cannot read the image volumes: {text[:80]!r}')
    paths = []
    for path in volumes:
        problem = volume_path_problem(path)
        if problem:
            raise ValueError(f'image declares an unsupported VOLUME {path!r}: {problem}')
        paths.append(posixpath.normpath(path))
    covered = {m.split(':', 1)[0] for m in SERVICE_TMPFS}
    extra = sorted(set(paths) - covered)
    if len(extra) > MAX_VOLUMES:
        raise ValueError(f'image declares {len(extra)} VOLUMEs; at most {MAX_VOLUMES} are supported')
    return extra


def seed_check_create_args(name, image, volumes):
    """`docker create` (never started) of the catalog image with the service's mounts.

    Nothing in the image runs. `docker cp <name>:<path>` then shows what the image
    itself ships at a declared VOLUME path, because a tmpfs is only mounted when a
    container starts, and Docker creates no anonymous volume for a path that a
    tmpfs covers. The container is removed with `docker rm -fv`.
    """
    tmpfs = []
    for mount in SERVICE_TMPFS + volume_tmpfs(volumes):
        tmpfs += ['--tmpfs', mount]
    return ['docker', 'create', '--name', name, '--network', 'none'] + tmpfs + [image]


def copy_out_args(container, path):
    return ['docker', 'cp', f'{container}:{path}', '-']


def volume_tmpfs(paths):
    """One bounded tmpfs per declared volume path that the policy does not already mount."""
    return tuple(f'{p}:{VOLUME_TMPFS_OPTIONS}' for p in paths)


def service_args(name, image, network, limits, volumes=()):
    """`docker run` for the catalog image: internal network only, nothing published.

    `volumes` are the image's declared VOLUME paths (from `parse_volumes`); each
    becomes a bounded tmpfs so that Docker creates no disk-backed anonymous volume.
    """
    return (['docker', 'run', '-d', '--rm', '--name', name,
             '--network', network, '--network-alias', SERVICE_ALIAS]
            + hardening(limits.memory, limits.cpus, limits.pids,
                        SERVICE_TMPFS + volume_tmpfs(volumes)) + [image])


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
