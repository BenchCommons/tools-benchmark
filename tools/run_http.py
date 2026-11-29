#!/usr/bin/env python3
"""Verify one `http` endpoint of one catalog implementation in Docker (spec 011).

    python3 tools/run_http.py <catalog-dir> <implementation-dir> --endpoint json
        [--variant default] [--out DIR] [--build-timeout 1800]
        [--start-timeout 120] [--date-delay 3]
        [--memory 1g] [--cpus 2] [--pids-limit 512] [--forwarder-image IMAGE]

Reference path for the server model, not the benchmarker: it builds the
variant's image, starts it as a named container on an internal network with
no way out (no capabilities, read-only root, memory, CPU and pid limits, see
spec 013), publishes the config `port` on a free local port through a small
forwarder container, waits until it answers HTTP, verifies the endpoint
untimed and always removes both containers and the network. `<implementation-dir>` is a directory
relative to the catalog root that holds `benchmark_config.json` (for example
`Go/gin`); catalog ids are not resolved here. Writes raw.txt (the BENCH_
marker line) and result.json to --out. Exit 0 only when the endpoint is
`verified`; `failed` and `unsupported` (stage B and C endpoints, a missing URL
key) exit 1. Nothing is timed: no load is applied and no timing key is written.
"""
import argparse
import json
import math
import ntpath
import os
import re
import subprocess
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import time  # noqa: E402
from docker_util import free_port, remove_container, remove_network  # noqa: E402
import signal  # noqa: E402
import http_runtime  # noqa: E402
from toolset.benchmark.test_types import http_type  # noqa: E402

VARIANT_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*$')


def load_test(impl_dir, variant):
    """(framework, test entry) for `variant` in benchmark_config.json, or SystemExit."""
    path = os.path.join(impl_dir, 'benchmark_config.json')
    try:
        with open(path, encoding='utf-8') as f:
            config = json.load(f)
    except (OSError, ValueError) as e:
        raise SystemExit(f'{path}: cannot read JSON: {e}')
    tests = config.get('tests') if isinstance(config, dict) else None
    entry = tests[0].get(variant) if isinstance(tests, list) and tests and isinstance(tests[0], dict) else None
    if not isinstance(entry, dict):
        raise SystemExit(f'{path}: no test variant {variant!r}')
    framework = config.get('framework')
    if not isinstance(framework, str) or not framework:
        raise SystemExit(f'{path}: "framework" must be a non-empty string')
    return framework, entry


def dockerfile_for(framework, variant, test):
    """TechEmpower naming: <framework>.dockerfile for `default`,
    <framework>-<variant>.dockerfile otherwise, or the `dockerfile` override."""
    override = test.get('dockerfile')
    if isinstance(override, str) and override:
        return override
    return f'{framework}.dockerfile' if variant == 'default' else f'{framework}-{variant}.dockerfile'


def resolve_dockerfile(impl, name):
    """(path, None) for a Dockerfile name inside `impl`, or (None, reason) (spec 011 R-12).

    The name comes from the catalog (the `dockerfile` override, or the
    `framework` field through the TechEmpower naming), and `docker build -f`
    accepts a file outside the build context. So the name must be a plain
    relative path: not absolute, no `..` segment, no NUL, no backslash, and the
    file's real path, after symlinks, must stay inside the real `impl`.
    """
    if not isinstance(name, str) or not name:
        return None, 'dockerfile name must be a non-empty string'
    if '\0' in name or '\\' in name:
        return None, f'dockerfile {name!r} must not contain NUL or backslash'
    # ntpath: a drive (`C:x`, `C:\\x`) is never relative to the directory, on any host OS
    if os.path.isabs(name) or name.startswith('~') or ntpath.splitdrive(name)[0]:
        return None, f'dockerfile {name!r} must be relative to the implementation directory'
    if '..' in name.split('/'):
        return None, f'dockerfile {name!r} must not contain .. segments'
    if name.endswith('/'):
        return None, f'dockerfile {name!r} must name a file, not a directory (no trailing /)'
    path = os.path.join(impl, name)
    real_impl = os.path.realpath(impl)
    real = os.path.realpath(path)
    try:
        inside = os.path.commonpath([real_impl, real]) == real_impl and real != real_impl
    except ValueError:  # different drives on Windows, or mixed absolute and relative paths
        inside = False
    if not inside:
        return None, f'dockerfile {name!r} resolves outside the implementation directory'
    if not os.path.isfile(real):
        return None, f'dockerfile not found: {name}'
    return path, None


def resolve_impl(root, rel):
    if os.path.isabs(rel) or '..' in rel.replace('\\', '/').split('/') or '\0' in rel:
        raise SystemExit(f'implementation directory {rel!r} must be relative to the catalog and free of ..')
    path = os.path.join(root, rel)
    if not os.path.isdir(path) or not os.path.realpath(path).startswith(os.path.realpath(root) + os.sep):
        raise SystemExit(f'implementation directory {rel!r} not found in {root}')
    return path


def validate_args(args):
    if args.endpoint not in http_type.ENDPOINTS:
        raise SystemExit(f'--endpoint must be one of {", ".join(http_type.ENDPOINTS)}')
    if not VARIANT_RE.match(args.variant):
        raise SystemExit(f'invalid variant {args.variant!r}')
    for name in ('build_timeout', 'start_timeout'):
        value = getattr(args, name)
        if not math.isfinite(value) or value <= 0:
            raise SystemExit(f'--{name.replace("_", "-")} must be a finite positive number')
    if not math.isfinite(args.date_delay) or args.date_delay < 0:
        raise SystemExit('--date-delay must be a finite number, 0 or more')
    try:
        http_runtime.Limits(args.memory, args.cpus, args.pids_limit)
    except ValueError as e:
        raise SystemExit(str(e))
    if not re.fullmatch(r'[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._-]+', args.forwarder_image):
        raise SystemExit('--forwarder-image must be a tagged image such as python:3.12.11-slim-bookworm')


def main(argv, fetch=http_type.fetch):
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument('catalog_dir')
    ap.add_argument('implementation')
    ap.add_argument('--endpoint', required=True)
    ap.add_argument('--variant', default='default')
    ap.add_argument('--out', default=None)
    ap.add_argument('--build-timeout', type=float, default=1800)
    ap.add_argument('--start-timeout', type=float, default=120)
    ap.add_argument('--date-delay', type=float, default=3.0)
    ap.add_argument('--memory', default=http_runtime.DEFAULT_MEMORY,
                    help='memory limit of the service container, swap included (default 1g)')
    ap.add_argument('--cpus', type=float, default=http_runtime.DEFAULT_CPUS,
                    help='CPU limit of the service container (default 2)')
    ap.add_argument('--pids-limit', type=int, default=http_runtime.DEFAULT_PIDS,
                    help='process limit of the service container (default 512)')
    ap.add_argument('--forwarder-image', default=http_runtime.FORWARDER_IMAGE,
                    help='stock Python image that runs tools/http_forward.py')
    args = ap.parse_args(argv)
    validate_args(args)

    root = os.path.abspath(args.catalog_dir)
    impl = resolve_impl(root, args.implementation)
    framework, test = load_test(impl, args.variant)
    out = args.out or os.path.join(root, 'results', 'http', args.implementation.replace(os.sep, '.'),
                                   args.variant)
    os.makedirs(out, exist_ok=True)

    reason = http_type.unsupported_reason(args.endpoint, test)
    url = None
    if reason:  # decided from the config alone: nothing is built or started
        outcome = http_type.Outcome(http_type.UNSUPPORTED, reason)
    else:  # a verifiable cell: build, start, verify, always stop
        outcome, url = run_container(args, impl, framework, test, fetch)
    markers = outcome.markers(args.endpoint, url)
    doc = {'implementation': args.implementation, 'variant': args.variant,
           'cell': {'endpoint': args.endpoint}, 'status': outcome.status,
           'reason': outcome.reason, 'findings': [f.as_dict() for f in outcome.findings]}
    with open(os.path.join(out, 'raw.txt'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(markers) + '\n')
    with open(os.path.join(out, 'result.json'), 'w', encoding='utf-8') as f:
        json.dump(doc, f, indent=2)
    print(json.dumps(doc))
    return 0 if outcome.status == http_type.VERIFIED else 1


def wait_until_serving(url, accept, fetch, timeout, interval=0.5):
    """True once `url` answers an HTTP request, False after `timeout` seconds.

    A TCP connect is not enough: Docker's port proxy accepts connections on the
    published port before the server inside the container is listening.
    """
    deadline = time.monotonic() + timeout
    while True:
        if fetch(url, accept).status is not None:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval)


def run_container(args, impl, framework, test, fetch):
    """(Outcome, url) for a verifiable cell. The container never outlives the call."""
    port = test.get('port')
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        return http_type.Outcome(http_type.FAILED, 'benchmark_config.json: port must be an integer 1-65535'), None
    dockerfile, problem = resolve_dockerfile(impl, dockerfile_for(framework, args.variant, test))
    if problem:  # nothing is built or started (spec 011 R-12)
        return http_type.Outcome(http_type.FAILED, problem), None
    image = 'bench-catalog/' + re.sub(r'[^a-z0-9._-]', '-', f'{framework}-{args.variant}'.lower()) + ':local'
    run_id = uuid.uuid4().hex[:12]
    name, forwarder, network = f'bench-http-{run_id}', f'bench-http-{run_id}-fwd', f'bench-http-net-{run_id}'
    limits = http_runtime.Limits(args.memory, args.cpus, args.pids_limit)
    host_port = free_port()
    url = f'http://127.0.0.1:{host_port}'
    created = []  # what exists and must be cleaned up: 'network', 'service', 'forwarder'

    def docker(cmd, timeout=60, what=None):
        what = what or f'docker {cmd[1]}'
        try:
            done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise _Step(f'timeout: {what} exceeded {timeout:g} s') from None
        if done.returncode:
            raise _Step(f'{what} failed (exit {done.returncode})'
                        + (f': {done.stderr.strip().splitlines()[-1]}' if done.stderr.strip() else ''))

    seed_check = f'bench-http-{run_id}-seed'

    def image_volumes(ref, label):
        try:
            done = subprocess.run(http_runtime.image_volumes_args(ref), capture_output=True,
                                  text=True, timeout=60)
        except subprocess.TimeoutExpired:
            raise _Step(f'timeout: docker image inspect of the volumes of {label} exceeded 60 s') from None
        if done.returncode:
            raise _Step(f'cannot inspect the volumes of {label} (exit {done.returncode})')
        try:
            return http_runtime.parse_volumes(done.stdout)
        except ValueError as e:
            raise _Step(str(e) if label == 'the image' else f'{label}: {e}') from None

    def terminated(signum, frame):
        # SIGTERM (CI cancel, `timeout`, docker stop of a wrapper) must still clean up
        raise _Terminated(signum)

    previous = signal.signal(signal.SIGTERM, terminated)
    try:
        build = subprocess.run(['docker', 'build', '-q', '-t', image, '-f', dockerfile, impl],
                               stdout=subprocess.DEVNULL, timeout=args.build_timeout)
        if build.returncode:
            return http_type.Outcome(http_type.FAILED, f'build failed (exit {build.returncode})'), None
        # declared VOLUMEs become bounded tmpfs; anything unreadable fails before a run (spec 013 R-10)
        try:
            volumes = image_volumes(image, 'the image')
        except _Step as e:
            return http_type.Outcome(http_type.FAILED, str(e)), None
        if volumes:
            created.append('seed-check')
            seeded = seeded_volumes(seed_check, image, volumes)
            if seeded:
                listing = ', '.join(p for p, _ in seeded)
                return http_type.Outcome(http_type.FAILED, (
                    f'image ships files at VOLUME {listing}; a VOLUME path is an empty bounded tmpfs '
                    'in the service, so these files would be hidden. Move them outside the VOLUME '
                    'path, or remove the VOLUME instruction, or create them at start-up')), None
        # the forwarder image is BT's, not the catalog's: have it before anything runs
        present = subprocess.run(http_runtime.image_present_args(args.forwarder_image),
                                 capture_output=True, text=True, timeout=60)
        if present.returncode:
            docker(http_runtime.pull_args(args.forwarder_image), timeout=600, what='docker pull')
        # a custom forwarder image must not bring a disk-backed anonymous volume either
        forwarder_volumes = image_volumes(args.forwarder_image, 'the forwarder image')
        if forwarder_volumes:
            return http_type.Outcome(http_type.FAILED, (
                f'the forwarder image {args.forwarder_image} declares VOLUME '
                f'{", ".join(forwarder_volumes)}; use an image without VOLUME instructions')), None
        created.append('network')
        docker(http_runtime.network_create_args(network), what='docker network create')
        created.append('service')
        docker(http_runtime.service_args(name, image, network, limits, volumes), what='docker run')
        created.append('forwarder')
        docker(http_runtime.forwarder_create_args(forwarder, host_port, port, args.forwarder_image),
               what='docker create')
        docker(http_runtime.network_connect_args(network, forwarder), what='docker network connect')
        docker(http_runtime.start_args(forwarder), what='docker start')
        route = test[http_type.ENDPOINTS[args.endpoint].url_key]
        if not wait_until_serving(url + route, args.endpoint, fetch, args.start_timeout):
            return http_type.Outcome(
                http_type.FAILED, f'no HTTP response on port {port} within {args.start_timeout:g} s'), None
        return http_type.verify_cell(args.endpoint, url, test, fetch, args.date_delay), url
    except _Step as e:
        return http_type.Outcome(http_type.FAILED, str(e)), None
    except subprocess.TimeoutExpired as e:
        # the build (and the image check) keep spec 011's message: `timeout: build exceeded N s`
        return http_type.Outcome(http_type.FAILED, f'timeout: {e.cmd[1]} exceeded {e.timeout:g} s'), None
    finally:
        # always, also on SIGTERM and Ctrl-C: ignore further signals while cleaning up,
        # remove both containers in any state, then the network
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        old_int = signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            if 'seed-check' in created:
                remove_container(seed_check)
            if 'service' in created:
                remove_container(name)
            if 'forwarder' in created:
                remove_container(forwarder)
            if 'network' in created:
                remove_network(network)
        finally:
            signal.signal(signal.SIGINT, old_int)
            signal.signal(signal.SIGTERM, previous)


class _Terminated(BaseException):
    """SIGTERM arrived during run_container; raised so that `finally` cleans up."""


# `docker cp` stderr for a path the image does not have; only this counts as "empty".
_MISSING_PATH_RE = re.compile(r'Could not find the file .+ in container ')

# Bounds of the seed check (spec 013 R-10): entries read per VOLUME path, bytes of one
# pax or GNU long-name record, and bytes after the end-of-archive marker.
SEED_MAX_ENTRIES = 50000
SEED_MAX_META = 1 << 20
SEED_MAX_TRAILER = 1 << 20
_BLOCK = 512


class _SeedVerdict(Exception):
    """Raised by the archive scan with the final reason (`str`) or a count (`int`)."""


def seeded_volumes(container, image, volumes, timeout=120):
    """[(path, entries)] for declared VOLUME paths where the image ships files (spec 013 R-10).

    Creates (never starts) `container` from `image` with the service's mounts and
    `--network none`, and reads `docker cp <container>:<path> -` as a tar stream with
    a small block parser that keeps no list of entries (memory stays constant):

    * the first entry is the path itself; if it is not a directory (a symlink, which
      would let the tmpfs hide the link's target, or a file), the cell fails;
    * a path is seeded as soon as one entry below it is not a directory; reading
      stops at that header, so a file's contents are never read;
    * a tree of empty directories is not seeded, and must end as a complete archive
      (two zero blocks); more than SEED_MAX_ENTRIES entries fail;
    * only `docker cp`'s "Could not find the file" error means the image has nothing
      there; any other nonzero exit, malformed or truncated archive, or more than
      `timeout` seconds per path raises _Step.

    The caller removes the container.
    """
    import threading
    try:
        made = subprocess.run(http_runtime.seed_check_create_args(container, image, volumes),
                              capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        raise _Step('timeout: docker create of the volume seed check exceeded 60 s') from None
    if made.returncode:
        raise _Step(f'docker create of the volume seed check failed (exit {made.returncode})')
    seeded = []
    for path in volumes:
        found = _seeded_entries(path, container, timeout, threading)
        if found:
            seeded.append((path, found))
    return seeded


def _read_exact(stream, n):
    data = b''
    while len(data) < n:
        chunk = stream.read(n - len(data))
        if not chunk:
            break
        data += chunk
    return data


def _skip(stream, n):
    while n > 0:
        chunk = stream.read(min(n, 65536))
        if not chunk:
            raise ValueError('truncated archive (data ends inside an entry)')
        n -= len(chunk)


def _scan_archive(stream, path):
    """Walk a tar stream block by block; raise _SeedVerdict(count) or ValueError.

    Only typeflags matter: directories (`5`) are counted and skipped, the pax (`x`,
    `g`) and GNU long-name (`L`, `K`) records are skipped (bounded), anything else
    below the root is a seeded entry. No member list is kept.
    """
    import tarfile
    entries = 0
    first = True
    while True:
        header = _read_exact(stream, _BLOCK)
        if len(header) < _BLOCK:
            raise ValueError('truncated archive (no end-of-archive marker)')
        if header == b'\0' * _BLOCK:
            second = _read_exact(stream, _BLOCK)
            if second != b'\0' * _BLOCK:
                raise ValueError('truncated archive (one zero block instead of two)')
            trailer = 0
            while True:  # whatever follows must be zero padding, and not much of it
                chunk = stream.read(65536)
                if not chunk:
                    break
                if chunk.strip(b'\0'):
                    raise ValueError('data after the end-of-archive marker')
                trailer += len(chunk)
                if trailer > SEED_MAX_TRAILER:
                    raise ValueError(f'more than {SEED_MAX_TRAILER} bytes after the end-of-archive marker')
            if first:
                raise ValueError('empty archive (not even the path itself)')
            raise _SeedVerdict(0)
        try:
            info = tarfile.TarInfo.frombuf(header, 'utf-8', 'surrogateescape')
        except tarfile.HeaderError as e:
            raise ValueError(f'bad header: {e}') from None
        kind = info.type
        if kind in (tarfile.XHDTYPE, tarfile.XGLTYPE, tarfile.GNUTYPE_LONGNAME, tarfile.GNUTYPE_LONGLINK):
            if info.size > SEED_MAX_META:
                raise ValueError(f'a metadata record of {info.size} bytes exceeds {SEED_MAX_META}')
            _skip(stream, -(-info.size // _BLOCK) * _BLOCK)
            continue
        entries += 1
        if entries > SEED_MAX_ENTRIES:
            raise _SeedVerdict(f'more than {SEED_MAX_ENTRIES} entries')
        if first:
            first = False
            if kind != tarfile.DIRTYPE:
                what = 'a symlink' if kind == tarfile.SYMTYPE else 'a hard link' if kind == tarfile.LNKTYPE \
                    else 'not a directory'
                raise _SeedVerdict(f'VOLUME {path} is {what} in the image; a declared VOLUME must be a '
                                   'real directory (point the VOLUME at the target directory instead)')
        elif kind != tarfile.DIRTYPE:
            raise _SeedVerdict(1)  # stop at the header: the data is never read
        if info.size:
            _skip(stream, -(-info.size // _BLOCK) * _BLOCK)


def _seeded_entries(path, container, timeout, threading):
    """1 if the image ships something under `path`, 0 if not, else _Step (fail closed)."""
    proc = subprocess.Popen(http_runtime.copy_out_args(container, path),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    timed_out = []

    def expire():
        timed_out.append(True)
        proc.kill()
    timer = threading.Timer(timeout, expire)
    timer.start()
    verdict, scan_error, completed = None, None, False
    try:
        try:
            _scan_archive(proc.stdout, path)
        except _SeedVerdict as v:
            verdict = v.args[0]
        except (ValueError, OSError) as e:
            scan_error = e
        completed = True
    finally:
        timer.cancel()
        # anything but a fully read archive (an early stop, an error, an interrupt such as
        # SIGTERM or Ctrl-C): kill the copy now instead of waiting for it
        if not (completed and verdict == 0 and scan_error is None) and proc.poll() is None:
            proc.kill()
        try:
            _, err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            _, err = proc.communicate()
    if timed_out:
        raise _Step(f'timeout: docker cp of VOLUME {path} for the seed check exceeded {timeout:g} s')
    if isinstance(verdict, int) and verdict:
        return verdict
    message = (err or b'').decode('utf-8', 'replace').strip()
    if proc.returncode and proc.returncode > 0:
        if _MISSING_PATH_RE.search(message):
            return 0  # the image has nothing at this path
        last = message.splitlines()[-1] if message else 'no message'
        raise _Step(f'docker cp of VOLUME {path} for the seed check failed '
                    f'(exit {proc.returncode}): {last}')
    if isinstance(verdict, str):
        raise _Step(f'seed check of VOLUME {path}: {verdict}')
    if scan_error is not None:
        raise _Step(f'docker cp of VOLUME {path} for the seed check returned an unreadable tar: {scan_error}')
    return 0


class _Step(Exception):
    """A docker step of run_container failed; the message is the failure reason."""


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except _Terminated as e:
        sys.exit(128 + e.args[0])
