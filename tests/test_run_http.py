import json
import os
import pathlib
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from toolset.benchmark.test_types import http_type

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import run_http  # noqa: E402

CATALOG = ROOT / "tests" / "fixtures" / "catalogs" / "web-frameworks"
IMPL = "Python/stdlib-server"
VECTORS = {c["name"]: c for c in json.loads(
    (ROOT / "tests" / "fixtures" / "http_vectors.json").read_text())["cases"]}


def _fetch_from(vector):
    queue = list(VECTORS[vector]["responses"])

    def fetch(url, accept="json"):
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        return http_type.Response(
            item.get("status"), {k.lower(): v for k, v in item.get("headers", {}).items()},
            item["body"].encode() if "body" in item else None, item.get("error"))
    return fetch


@pytest.fixture
def docker(monkeypatch):
    """Mocked docker: records every command; `state` steers the outcome."""
    state = SimpleNamespace(calls=[], build_rc=0, run_rc=0, timeout_on=None, port_open=True,
                            fail_on=None, image_present=True, volumes="null", seeded=[],
                            forwarder_volumes="null")

    def fake(cmd, **kw):
        state.calls.append(cmd)
        if cmd[0] != "docker":
            raise AssertionError(cmd)
        if cmd[1] == state.timeout_on or " ".join(cmd[1:3]) == state.timeout_on:
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        rc = {"build": state.build_rc, "run": state.run_rc}.get(cmd[1], 0)
        op = _op(cmd)
        if op == "image inspect" and not state.image_present:
            rc = 1
        if op == state.fail_on:
            rc = 1
        if op in ("image volumes", "forwarder volumes"):
            out = state.forwarder_volumes if op == "forwarder volumes" else state.volumes
            return SimpleNamespace(returncode=rc, stdout=out + "\n", stderr="")
        return SimpleNamespace(returncode=rc, stdout="", stderr="")

    monkeypatch.setattr(run_http.subprocess, "run", fake)

    def fake_seeded(container, image, volumes, timeout=120):
        state.calls.append(["docker", "seed-check", container, image, *volumes])
        if state.fail_on == "seed-check":
            raise run_http._Step("docker create of the volume seed check failed (exit 1)")
        return state.seeded
    monkeypatch.setattr(run_http, "seeded_volumes", fake_seeded)
    monkeypatch.setattr(run_http, "wait_until_serving",
                        lambda url, accept, fetch, timeout, **k: state.port_open)
    return state


def _drive(tmp_path, *extra, fetch=None, endpoint="json", variant="default"):
    argv = [str(CATALOG), IMPL, "--endpoint", endpoint, "--variant", variant,
            "--out", str(tmp_path), "--date-delay", "0", *extra]
    rc = run_http.main(argv, fetch=fetch or _fetch_from("json ok"))
    return rc, json.loads((tmp_path / "result.json").read_text()), (tmp_path / "raw.txt").read_text()


def _op(cmd):
    if cmd[1] == "image" and "{{json .Config.Volumes}}" in cmd:
        return "forwarder volumes" if cmd[-1].startswith("python:") else "image volumes"
    return " ".join(cmd[1:3]) if cmd[1] in ("network", "image") else cmd[1]


def _kinds(state):
    """`build`, `image volumes`, `image inspect`, `network create`, `run`, `create`,
    `network connect`, `start`, `rm`, `network rm` (`pull` when the forwarder image is missing)."""
    return [_op(c) for c in state.calls]


FULL = ["build", "image volumes", "image inspect", "forwarder volumes", "network create", "run",
        "create", "network connect", "start", "rm", "rm", "network rm"]


def test_verified_cell(docker, tmp_path):
    rc, doc, raw = _drive(tmp_path)
    assert rc == 0 and doc["status"] == "verified" and doc["reason"] is None
    assert doc["cell"] == {"endpoint": "json"} and doc["variant"] == "default"
    assert raw.startswith("BENCH_VERIFY_OK endpoint=json url=http://127.0.0.1:")
    assert _kinds(docker) == FULL


def test_containers_are_named_published_through_the_forwarder_and_killed_by_name(docker, tmp_path):
    _drive(tmp_path)
    run = next(c for c in docker.calls if c[1] == "run")
    create = next(c for c in docker.calls if c[1] == "create")
    name = run[run.index("--name") + 1]
    forwarder = create[create.index("--name") + 1]
    assert name.startswith("bench-http-") and "--rm" in run and "-d" in run
    assert forwarder == name + "-fwd"
    # nothing is published by the service; the forwarder publishes on loopback only
    assert "-p" not in run and "--publish" not in run
    published = create[create.index("-p") + 1]
    assert published.startswith("127.0.0.1:") and published.endswith(":8080")
    assert ["docker", "rm", "-fv", name] in docker.calls and ["docker", "rm", "-fv", forwarder] in docker.calls
    network = run[run.index("--network") + 1]
    assert ["docker", "network", "rm", network] in docker.calls


def test_containers_are_killed_before_the_network_is_removed(docker, tmp_path):
    _drive(tmp_path)
    kinds = _kinds(docker)
    assert kinds.index("network rm") > max(i for i, k in enumerate(kinds) if k == "rm")


def test_the_service_runs_with_the_isolation_policy(docker, tmp_path):
    _drive(tmp_path)
    run = next(c for c in docker.calls if c[1] == "run")
    _assert_isolated(run, "1g", "2", "512")
    create = next(c for c in docker.calls if c[1] == "create")
    _assert_isolated(create, "64m", "0.5", "64")


def test_limits_are_passed_through(docker, tmp_path):
    _drive(tmp_path, "--memory", "2g", "--cpus", "1.5", "--pids-limit", "100")
    run = next(c for c in docker.calls if c[1] == "run")
    _assert_isolated(run, "2g", "1.5", "100")


def test_no_timing_anywhere(docker, tmp_path):
    rc, doc, raw = _drive(tmp_path)
    for text in (raw, json.dumps(doc)):
        for token in ("STARTTIME", "ENDTIME", "RESULT_BEGIN", "mean", "times", "results"):
            assert token not in text


def test_failed_verification_exits_1_and_still_kills(docker, tmp_path):
    rc, doc, raw = _drive(tmp_path, fetch=_fetch_from("json wrong message"))
    assert rc == 1 and doc["status"] == "failed" and "Expected message" in doc["reason"]
    assert raw.startswith("BENCH_VERIFY_FAIL endpoint=json Expected message")
    assert _kinds(docker) == FULL


def test_warnings_do_not_fail(docker, tmp_path):
    rc, doc, _ = _drive(tmp_path, fetch=_fetch_from("json extra key warns"))
    assert rc == 0 and doc["status"] == "verified"
    assert [f["level"] for f in doc["findings"]] == ["warn"]


@pytest.mark.parametrize("endpoint", ["db", "query", "fortune", "update", "cached-query"])
def test_stage_b_and_c_are_unsupported_without_building(docker, tmp_path, endpoint):
    rc, doc, raw = _drive(tmp_path, endpoint=endpoint, fetch=None)
    assert rc == 1 and doc["status"] == "unsupported" and "declared, not verified" in doc["reason"]
    assert raw.startswith(f"BENCH_UNSUPPORTED endpoint={endpoint} ")
    assert docker.calls == []


def test_missing_url_key_is_unsupported_without_building(docker, tmp_path):
    rc, doc, _ = _drive(tmp_path, endpoint="plaintext", variant="bad-port")
    assert rc == 1 and doc["status"] == "unsupported" and "plaintext_url" in doc["reason"]
    assert docker.calls == []


def test_build_failure_starts_nothing(docker, tmp_path):
    docker.build_rc = 1
    rc, doc, raw = _drive(tmp_path)
    assert rc == 1 and doc["status"] == "failed" and "build failed" in doc["reason"]
    assert _kinds(docker) == ["build"] and raw.startswith("BENCH_VERIFY_FAIL endpoint=json build failed")


def test_build_timeout(docker, tmp_path):
    docker.timeout_on = "build"
    rc, doc, _ = _drive(tmp_path, "--build-timeout", "5")
    assert rc == 1 and doc["reason"] == "timeout: build exceeded 5 s"
    assert _kinds(docker) == ["build"]


def test_run_failure_kills(docker, tmp_path):
    docker.run_rc = 125
    rc, doc, _ = _drive(tmp_path)
    assert rc == 1 and "docker run failed" in doc["reason"]
    assert _kinds(docker) == ["build", "image volumes", "image inspect", "forwarder volumes",
                              "network create", "run", "rm", "network rm"]


@pytest.mark.parametrize("step,kinds", [
    ("image volumes", ["build", "image volumes"]),
    ("forwarder volumes", ["build", "image volumes", "image inspect", "forwarder volumes"]),
    ("network create", ["build", "image volumes", "image inspect", "forwarder volumes",
                        "network create", "network rm"]),
    ("create", ["build", "image volumes", "image inspect", "forwarder volumes", "network create",
                "run", "create", "rm", "rm", "network rm"]),
    ("network connect", ["build", "image volumes", "image inspect", "forwarder volumes",
                         "network create", "run", "create", "network connect", "rm", "rm",
                         "network rm"]),
    ("start", ["build", "image volumes", "image inspect", "forwarder volumes", "network create",
               "run", "create", "network connect", "start", "rm", "rm", "network rm"]),
    ("pull", ["build", "image volumes", "image inspect", "pull"]),
])
def test_a_failing_docker_step_fails_the_cell_and_cleans_up(docker, tmp_path, step, kinds):
    docker.fail_on = step
    docker.image_present = step != "pull"
    rc, doc, raw = _drive(tmp_path)
    assert rc == 1 and doc["status"] == "failed" and raw.startswith("BENCH_VERIFY_FAIL endpoint=json ")
    assert _kinds(docker) == kinds


def test_declared_volumes_become_bounded_tmpfs_on_the_service(docker, tmp_path):
    docker.volumes = '{"/data":{},"/srv/cache":{},"/tmp":{}}'
    rc, _, _ = _drive(tmp_path)
    assert rc == 0
    kinds = _kinds(docker)
    assert kinds[:3] == ["build", "image volumes", "seed-check"] and kinds.count("rm") == 3
    check = next(c for c in docker.calls if c[1] == "seed-check")
    assert check[-2:] == ["/data", "/srv/cache"]
    assert ["docker", "rm", "-fv", check[2]] in docker.calls
    run = next(c for c in docker.calls if c[1] == "run")
    tmpfs = [run[i + 1] for i, a in enumerate(run) if a == "--tmpfs"]
    assert "/data:rw,noexec,nosuid,nodev,size=64m" in tmpfs
    assert "/srv/cache:rw,noexec,nosuid,nodev,size=64m" in tmpfs
    assert [t.split(":")[0] for t in tmpfs].count("/tmp") == 1  # already a policy tmpfs
    assert "-v" not in run and "--volume" not in run and "--mount" not in run


@pytest.mark.parametrize("volumes,reason", [
    ('{"/":{}}', "unsupported VOLUME '/'"),
    ('{"//data":{}}', "leading double slash"),
    ('{"//":{}}', "unsupported VOLUME"),
    ('{"/data//x":{}}', "empty"),
    ('{"/proc":{}}', "/proc is a system file system"),
    ('{"/proc/sys":{}}', "/proc is a system file system"),
    ('{"/sys/fs/cgroup":{}}', "/sys is a system file system"),
    ('{"/dev":{}}', "/dev is a system file system"),
    ('{"/dev/shm":{}}', "/dev is a system file system"),
    ('{"/etc/hosts":{}}', "managed by Docker"),
    ('{"/etc/resolv.conf":{}}', "managed by Docker"),
    ('{"/etc/hostname":{}}', "managed by Docker"),
    ('{"/data,size=10g":{}}', "unsupported VOLUME"),
    ('{"/a:b":{}}', "unsupported VOLUME"),
    ('{"relative":{}}', "unsupported VOLUME"),
    ('{"/x/../etc":{}}', "unsupported VOLUME"),
    ('{"/a b":{}}', "unsupported VOLUME"),
    ('["/data"]', "cannot read the image volumes"),
    ("not json", "cannot read the image volumes"),
    ('{' + ",".join(f'"/v{i}":{{}}' for i in range(9)) + '}', "at most 8 are supported"),
])
def test_an_unsupported_declared_volume_fails_before_any_container(docker, tmp_path, volumes, reason):
    docker.volumes = volumes
    rc, doc, raw = _drive(tmp_path)
    assert rc == 1 and doc["status"] == "failed" and reason in doc["reason"], doc
    assert _kinds(docker) == ["build", "image volumes"]  # no network, no container


@pytest.mark.parametrize("ok", ["/procfs", "/devdata", "/system", "/etc/hosts.d", "/data/"])
def test_names_that_only_look_like_system_paths_are_accepted(docker, tmp_path, ok):
    docker.volumes = '{"%s":{}}' % ok
    rc, _, _ = _drive(tmp_path)
    assert rc == 0


def test_an_image_that_seeds_a_volume_fails_with_an_actionable_reason(docker, tmp_path):
    docker.volumes = '{"/data":{},"/cache":{}}'
    docker.seeded = [("/data", 3), ("/cache", 100)]
    rc, doc, _ = _drive(tmp_path)
    assert rc == 1 and doc["status"] == "failed"
    assert "image ships files at VOLUME /data, /cache; a VOLUME path is an empty bounded tmpfs" in doc["reason"]
    assert "Move them outside the VOLUME path" in doc["reason"]
    kinds = _kinds(docker)
    assert kinds == ["build", "image volumes", "seed-check", "rm"]  # nothing ran, check removed


# --- the seed check itself (spec 013 R-10): fail closed on anything but a missing path ---

import io
import tarfile as _tarfile

_REAL_POPEN = subprocess.Popen  # captured at import, before any test patches it


def _tar(*members):
    """Tar bytes for (name, kind, size) with kind 'dir', 'file' or 'link'; file data is zeros."""
    buf = io.BytesIO()
    with _tarfile.open(fileobj=buf, mode="w") as tar:
        for name, kind, size in members:
            info = _tarfile.TarInfo(name)
            if kind == "dir":
                info.type = _tarfile.DIRTYPE
                tar.addfile(info)
            elif kind == "link":
                info.type, info.linkname = _tarfile.SYMTYPE, "/etc/passwd"
                tar.addfile(info)
            else:
                info.size = size
                tar.addfile(info, io.BytesIO(b"\0" * size))
    return buf.getvalue()


class _FakeCp:
    """Stands in for the `docker cp` Popen: `stdout` is what the stream yields."""

    def __init__(self, stdout, returncode=0, stderr=b"", hang=False, running=False):
        self.stdout = stdout if hasattr(stdout, "read") else io.BytesIO(stdout)
        self._rc, self._err, self._hang, self._running = returncode, stderr, hang, running
        self.returncode = None
        self.killed = False

    def kill(self):
        self.killed = True
        self._hang = False

    def poll(self):
        # a copy that already wrote everything has exited; a stalled one is still running
        return None if (self._hang or self._running) else self._rc

    def communicate(self, timeout=None):
        if self._hang:
            raise subprocess.TimeoutExpired("docker cp", timeout)
        self.returncode = -9 if self.killed and self._rc == 0 else self._rc
        return b"", self._err


@pytest.fixture
def cp(monkeypatch):
    """Drive seeded_volumes with a fake `docker create` and fake `docker cp` streams."""
    calls = []
    streams = {}

    def run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def popen(cmd, **kw):
        calls.append(cmd)
        path = cmd[2].split(":", 1)[1]
        item = streams[path]
        return item() if callable(item) else item
    monkeypatch.setattr(run_http.subprocess, "run", run)
    monkeypatch.setattr(run_http.subprocess, "Popen", popen)
    return SimpleNamespace(calls=calls, streams=streams)


def test_seed_check_counts_a_file_and_stops_at_its_header(cp):
    cp.streams["/data"] = _FakeCp(_tar(("data", "dir", 0), ("data/a.txt", "file", 5)), running=True)
    assert run_http.seeded_volumes("c", "img", ["/data"]) == [("/data", 1)]
    assert cp.streams["/data"].killed  # stopped early: the still-running copy is killed


def test_seed_check_a_symlink_counts_as_seeded(cp):
    cp.streams["/data"] = _FakeCp(_tar(("data", "dir", 0), ("data/l", "link", 0)))
    assert run_http.seeded_volumes("c", "img", ["/data"]) == [("/data", 1)]


def test_seed_check_empty_directories_are_not_seeded(cp):
    cp.streams["/data"] = _FakeCp(_tar(("data", "dir", 0), ("data/logs", "dir", 0),
                                       ("data/logs/old", "dir", 0)))
    cp.streams["/empty"] = _FakeCp(_tar(("empty", "dir", 0)))
    assert run_http.seeded_volumes("c", "img", ["/data", "/empty"]) == []


def test_seed_check_a_missing_path_is_empty(cp):
    cp.streams["/data"] = _FakeCp(b"", returncode=1,
                                  stderr=b"Error response from daemon: Could not find the file /data in container c\n")
    assert run_http.seeded_volumes("c", "img", ["/data"]) == []


@pytest.mark.parametrize("stderr", [
    b"Error response from daemon: No such container: c\n",
    b"Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?\n",
    b"",
])
def test_seed_check_any_other_docker_cp_failure_fails_closed(cp, stderr):
    cp.streams["/data"] = _FakeCp(b"", returncode=1, stderr=stderr)
    with pytest.raises(run_http._Step, match="docker cp of VOLUME /data for the seed check failed .exit 1."):
        run_http.seeded_volumes("c", "img", ["/data"])


def test_seed_check_a_failure_after_partial_directory_output_fails_closed(cp):
    # the tar started (directories only) and then the copy broke: not "empty"
    data = _tar(("data", "dir", 0), ("data/sub", "dir", 0))
    cp.streams["/data"] = _FakeCp(data[:600], returncode=1, stderr=b"unexpected EOF\n")
    with pytest.raises(run_http._Step, match="failed .exit 1.: unexpected EOF"):
        run_http.seeded_volumes("c", "img", ["/data"])


@pytest.mark.parametrize("stream", [b"this is not a tar stream" * 50, b"\0" * 100])
def test_seed_check_a_malformed_tar_with_exit_0_fails_closed(cp, stream):
    cp.streams["/data"] = _FakeCp(stream)
    with pytest.raises(run_http._Step, match="returned an unreadable tar"):
        run_http.seeded_volumes("c", "img", ["/data"])


def test_seed_check_a_truncated_tar_with_exit_0_fails_closed(cp):
    data = _tar(("data", "dir", 0), ("data/sub", "dir", 0))
    cp.streams["/data"] = _FakeCp(data[:700])  # cut inside a header
    with pytest.raises(run_http._Step, match="returned an unreadable tar"):
        run_http.seeded_volumes("c", "img", ["/data"])


def _header(name, kind, size=0):
    """One ustar header block built with TarInfo.tobuf: no payload is written or needed,
    so a 4 GiB size costs 512 bytes on every Python version (issue #74)."""
    info = _tarfile.TarInfo(name)
    info.type = {"dir": _tarfile.DIRTYPE, "file": _tarfile.REGTYPE, "link": _tarfile.SYMTYPE}[kind]
    info.size = size if kind == "file" else 0
    if kind == "link":
        info.linkname = "/real"
    return info.tobuf(_tarfile.USTAR_FORMAT, "utf-8", "strict")


class _HugeSeed(io.RawIOBase):
    """A tar stream whose second member claims 4 GiB; reading past its header is an error."""

    def __init__(self):
        self._head = _header("data", "dir") + _header("data/huge.bin", "file", 4 << 30)
        self.pos = 0
        self.limit = len(self._head) + 64 * 1024  # tolerance for buffered read-ahead

    def readable(self):
        return True

    def readinto(self, b):
        if self.pos >= self.limit:
            raise AssertionError("the seed check read the contents of a large file")
        chunk = (self._head[self.pos:] if self.pos < len(self._head) else b"\0" * 512)[:len(b)]
        b[:len(chunk)] = chunk
        self.pos += len(chunk)
        return len(chunk)


def test_the_huge_fixture_is_built_without_a_payload():
    assert len(_HugeSeed()._head) == 1024
    info = _tarfile.TarInfo.frombuf(_HugeSeed()._head[512:], "utf-8", "strict")
    assert info.size == 4 << 30 and info.isfile()


def test_seed_check_a_large_seed_is_found_without_reading_its_contents(cp):
    stream = _HugeSeed()
    cp.streams["/data"] = _FakeCp(io.BufferedReader(stream), running=True)
    assert run_http.seeded_volumes("c", "img", ["/data"]) == [("/data", 1)]
    assert stream.pos <= stream.limit


def test_seed_check_a_stalled_copy_times_out_and_fails_closed(cp, monkeypatch):
    import time
    # a process that never writes, like a hung `docker cp`
    monkeypatch.setattr(run_http.subprocess, "Popen", lambda cmd, **kw: _REAL_POPEN(
        [sys.executable, "-c", "import time; time.sleep(60)"], **kw))
    started = time.monotonic()
    with pytest.raises(run_http._Step, match=r"timeout: docker cp of VOLUME /data for the seed check exceeded 0.5 s"):
        run_http.seeded_volumes("c", "img", ["/data"], timeout=0.5)
    assert time.monotonic() - started < 20


@pytest.mark.parametrize("kind,what", [("link", "a symlink"), ("file", "not a directory")])
def test_seed_check_a_volume_path_that_is_not_a_directory_fails(cp, kind, what):
    # issue #71: `ln -s /real /data; VOLUME /data` showed only the link, and the tmpfs
    # would then hide /real's files
    cp.streams["/data"] = _FakeCp(_header("data", kind) + b"\0" * 1024)
    with pytest.raises(run_http._Step, match=f"VOLUME /data is {what} in the image; a declared VOLUME "
                                             "must be a real directory"):
        run_http.seeded_volumes("c", "img", ["/data"])


def test_seed_check_long_names_in_pax_and_gnu_records_are_followed(cp):
    deep = "data/" + "/".join(["d" * 60] * 4)  # > 100 characters: needs a long-name record
    buf = io.BytesIO()
    for fmt in (_tarfile.PAX_FORMAT, _tarfile.GNU_FORMAT):
        buf = io.BytesIO()
        with _tarfile.open(fileobj=buf, mode="w", format=fmt) as tar:
            for name in ("data", deep):
                info = _tarfile.TarInfo(name)
                info.type = _tarfile.DIRTYPE
                tar.addfile(info)
        cp.streams["/data"] = _FakeCp(buf.getvalue())
        assert run_http.seeded_volumes("c", "img", ["/data"]) == []
        with_file = io.BytesIO()
        with _tarfile.open(fileobj=with_file, mode="w", format=fmt) as tar:
            d = _tarfile.TarInfo("data")
            d.type = _tarfile.DIRTYPE
            tar.addfile(d)
            f = _tarfile.TarInfo(deep + "/f.txt")
            f.size = 3
            tar.addfile(f, io.BytesIO(b"abc"))
        cp.streams["/data"] = _FakeCp(with_file.getvalue(), running=True)
        assert run_http.seeded_volumes("c", "img", ["/data"]) == [("/data", 1)]


def test_seed_check_an_oversized_metadata_record_fails_closed(cp):
    info = _tarfile.TarInfo("././@LongLink")
    info.type = _tarfile.GNUTYPE_LONGNAME
    info.size = run_http.SEED_MAX_META + 1
    cp.streams["/data"] = _FakeCp(_header("data", "dir") + info.tobuf(_tarfile.USTAR_FORMAT, "utf-8", "strict"))
    with pytest.raises(run_http._Step, match="metadata record"):
        run_http.seeded_volumes("c", "img", ["/data"])


class _ManyDirs(io.RawIOBase):
    """`count` directory headers then the end-of-archive marker, generated on the fly."""

    def __init__(self, count):
        self.blocks = iter([_header("data", "dir")]
                           + [None] * count + [b"\0" * 512, b"\0" * 512])
        self.n, self.buf = 0, b""

    def readable(self):
        return True

    def readinto(self, b):
        while len(self.buf) < len(b):
            block = next(self.blocks, b"")
            if block is None:
                self.n += 1
                block = _header(f"data/d{self.n}", "dir")
            if not block:
                break
            self.buf += block
        chunk, self.buf = self.buf[:len(b)], self.buf[len(b):]
        b[:len(chunk)] = chunk
        return len(chunk)


def test_seed_check_ordinary_empty_directories_still_pass(cp):
    cp.streams["/data"] = _FakeCp(io.BufferedReader(_ManyDirs(500)))
    assert run_http.seeded_volumes("c", "img", ["/data"]) == []


def test_seed_check_a_directory_heavy_archive_fails_at_the_cap_with_bounded_memory(cp):
    # issue #73: 400,000 empty directories took ~70 s and 223 MB RSS with tarfile's member list
    import time
    import tracemalloc
    cp.streams["/data"] = _FakeCp(io.BufferedReader(_ManyDirs(400_000)), running=True)
    tracemalloc.start()
    started = time.monotonic()
    try:
        with pytest.raises(run_http._Step, match=f"more than {run_http.SEED_MAX_ENTRIES} entries"):
            run_http.seeded_volumes("c", "img", ["/data"])
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 8 << 20, peak  # constant memory: no list of members
    assert time.monotonic() - started < 30
    assert cp.streams["/data"].killed


def test_seed_check_just_under_the_cap_is_empty(cp, monkeypatch):
    monkeypatch.setattr(run_http, "SEED_MAX_ENTRIES", 1000)
    cp.streams["/data"] = _FakeCp(io.BufferedReader(_ManyDirs(999)))  # + the root = 1000
    assert run_http.seeded_volumes("c", "img", ["/data"]) == []
    cp.streams["/data"] = _FakeCp(io.BufferedReader(_ManyDirs(1000)), running=True)
    with pytest.raises(run_http._Step, match="more than 1000 entries"):
        run_http.seeded_volumes("c", "img", ["/data"])


def test_seed_check_an_interrupt_kills_a_running_copy_at_once(cp, monkeypatch):
    # issue #72: cleanup used to wait up to 30 s in communicate() before killing
    import time
    proc = _REAL_POPEN([sys.executable, "-c",
                        "import sys,time; sys.stdout.buffer.write(b'\\0'*0); sys.stdout.flush(); time.sleep(60)"],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    cp.streams["/data"] = lambda: proc

    def interrupted(stream, path):
        raise KeyboardInterrupt
    monkeypatch.setattr(run_http, "_scan_archive", interrupted)
    started = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        run_http.seeded_volumes("c", "img", ["/data"])
    assert time.monotonic() - started < 3
    assert proc.poll() is not None and proc.returncode < 0  # killed, not waited for


def test_an_interrupt_in_the_seed_check_still_removes_the_check_container(docker, tmp_path, monkeypatch):
    docker.volumes = '{"/data":{}}'

    def interrupted(container, image, volumes, timeout=120):
        docker.calls.append(["docker", "seed-check", container])
        raise KeyboardInterrupt
    monkeypatch.setattr(run_http, "seeded_volumes", interrupted)
    with pytest.raises(KeyboardInterrupt):
        _drive(tmp_path)
    assert _kinds(docker) == ["build", "image volumes", "seed-check", "rm"]


def test_a_seed_check_error_stops_before_the_service_and_removes_the_check(docker, tmp_path, monkeypatch):
    docker.volumes = '{"/data":{}}'

    def broken(container, image, volumes, timeout=120):
        docker.calls.append(["docker", "seed-check", container])
        raise run_http._Step("docker cp of VOLUME /data for the seed check failed (exit 1): boom")
    monkeypatch.setattr(run_http, "seeded_volumes", broken)
    rc, doc, raw = _drive(tmp_path)
    assert rc == 1 and doc["reason"].startswith("docker cp of VOLUME /data for the seed check failed")
    assert raw.startswith("BENCH_VERIFY_FAIL endpoint=json docker cp of VOLUME /data")
    assert _kinds(docker) == ["build", "image volumes", "seed-check", "rm"]  # no network, no service


def test_a_failing_seed_check_fails_closed_and_is_removed(docker, tmp_path):
    docker.volumes = '{"/data":{}}'
    docker.fail_on = "seed-check"
    rc, doc, _ = _drive(tmp_path)
    assert rc == 1 and "seed check failed" in doc["reason"]
    assert _kinds(docker) == ["build", "image volumes", "seed-check", "rm"]


def test_a_forwarder_image_with_a_volume_is_refused_before_anything_runs(docker, tmp_path):
    docker.forwarder_volumes = '{"/var/lib/x":{}}'
    rc, doc, _ = _drive(tmp_path, "--forwarder-image", "python:3.13-slim")
    assert rc == 1 and "the forwarder image python:3.13-slim declares VOLUME /var/lib/x" in doc["reason"]
    assert "network create" not in _kinds(docker) and "run" not in _kinds(docker)


def test_an_unreadable_forwarder_volume_list_fails_closed(docker, tmp_path):
    docker.forwarder_volumes = "garbage"
    rc, doc, _ = _drive(tmp_path)
    assert rc == 1 and "the forwarder image: cannot read the image volumes" in doc["reason"]


@pytest.mark.parametrize("which,label", [("image volumes", "the image"),
                                         ("forwarder volumes", "the forwarder image")])
def test_a_volume_inspect_timeout_names_what_timed_out(docker, tmp_path, monkeypatch, which, label):
    real = run_http.subprocess.run

    def slow(cmd, **kw):
        if _op(cmd) == which:
            docker.calls.append(cmd)
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        return real(cmd, **kw)
    monkeypatch.setattr(run_http.subprocess, "run", slow)
    rc, doc, _ = _drive(tmp_path)
    assert rc == 1 and doc["reason"] == f"timeout: docker image inspect of the volumes of {label} exceeded 60 s"
    assert "run" not in _kinds(docker)


def test_an_image_volume_inspect_failure_fails_closed(docker, tmp_path):
    docker.fail_on = "image volumes"
    rc, doc, _ = _drive(tmp_path)
    assert rc == 1 and "cannot inspect the volumes of the image" in doc["reason"]
    assert _kinds(docker) == ["build", "image volumes"]


def test_the_forwarder_image_is_pulled_before_anything_starts(docker, tmp_path):
    docker.image_present = False
    rc, _, _ = _drive(tmp_path)
    kinds = _kinds(docker)
    assert rc == 0 and kinds.index("pull") < kinds.index("network create") < kinds.index("run")
    pull = next(c for c in docker.calls if c[1] == "pull")
    assert pull[-1] == "python:3.12.11-slim-bookworm"


@pytest.mark.parametrize("step,message", [
    ("create", "timeout: docker create exceeded 60 s"),
    ("network create", "timeout: docker network create exceeded 60 s"),
    ("start", "timeout: docker start exceeded 60 s"),
])
def test_a_docker_step_timeout_names_the_command_and_cleans_up(docker, tmp_path, step, message):
    docker.timeout_on = step
    rc, doc, _ = _drive(tmp_path)
    assert rc == 1 and doc["reason"] == message
    assert _kinds(docker)[-1] == "network rm"


def test_sigterm_during_the_wait_still_removes_everything(docker, tmp_path, monkeypatch):
    import signal

    def term(url, accept, fetch, timeout, **k):
        signal.raise_signal(signal.SIGTERM)  # what CI cancel or `timeout` sends
        raise AssertionError("the handler must interrupt the wait")
    monkeypatch.setattr(run_http, "wait_until_serving", term)
    with pytest.raises(run_http._Terminated):
        _drive(tmp_path)
    assert _kinds(docker)[-3:] == ["rm", "rm", "network rm"]
    assert signal.getsignal(signal.SIGTERM) is not run_http.signal.SIG_IGN


def test_ctrl_c_during_the_wait_still_removes_everything(docker, tmp_path, monkeypatch):
    def interrupt(url, accept, fetch, timeout, **k):
        raise KeyboardInterrupt
    monkeypatch.setattr(run_http, "wait_until_serving", interrupt)
    with pytest.raises(KeyboardInterrupt):
        _drive(tmp_path)
    assert _kinds(docker)[-3:] == ["rm", "rm", "network rm"]


def test_invalid_limits_exit_before_docker(docker, tmp_path):
    for flag, value in (("--memory", "lots"), ("--memory", "0"), ("--memory", "1g; rm"),
                        ("--cpus", "0"), ("--cpus", "nan"), ("--pids-limit", "0"),
                        ("--forwarder-image", "python")):
        with pytest.raises(SystemExit):
            run_http.main([str(CATALOG), IMPL, "--endpoint", "json", flag, value, "--out", str(tmp_path)])
    assert docker.calls == []


def test_wait_until_serving_retries_until_an_answer(monkeypatch):
    answers = iter([http_type.Response(None, {}, None, "refused"),
                    http_type.Response(None, {}, None, "reset"), http_type.Response(200)])
    monkeypatch.setattr(run_http.time, "sleep", lambda s: None)
    assert run_http.wait_until_serving("http://x/json", "json", lambda u, a: next(answers), 30)


def test_wait_until_serving_gives_up(monkeypatch):
    clock = iter(range(0, 100, 10))
    monkeypatch.setattr(run_http.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(run_http.time, "sleep", lambda s: None)
    refused = http_type.Response(None, {}, None, "refused")
    assert run_http.wait_until_serving("http://x/json", "json", lambda u, a: refused, 25) is False


def test_port_never_answers_is_a_failure_and_kills(docker, tmp_path):
    docker.port_open = False
    rc, doc, _ = _drive(tmp_path, "--start-timeout", "3", variant="bad-port")
    assert rc == 1 and doc["status"] == "failed"
    assert doc["reason"] == "no HTTP response on port 9090 within 3 s"
    assert _kinds(docker) == FULL


@pytest.mark.parametrize("variant,expected", [
    ("default", "stdlib-server.dockerfile"), ("wrong", "stdlib-server-wrong.dockerfile")])
def test_dockerfile_naming(variant, expected):
    assert run_http.dockerfile_for("stdlib-server", variant, {}) == expected
    assert run_http.dockerfile_for("x", variant, {"dockerfile": "custom.dockerfile"}) == "custom.dockerfile"


def test_missing_dockerfile_is_a_failure(docker, tmp_path):
    catalog = tmp_path / "cat"
    shutil.copytree(CATALOG, catalog)
    (catalog / IMPL / "stdlib-server.dockerfile").unlink()
    rc = run_http.main([str(catalog), IMPL, "--endpoint", "json", "--out", str(tmp_path / "o"),
                        "--date-delay", "0"], fetch=_fetch_from("json ok"))
    assert rc == 1 and docker.calls == []
    assert "dockerfile not found" in json.loads((tmp_path / "o" / "result.json").read_text())["reason"]


# --- spec 011 R-12: the Dockerfile stays inside the implementation directory (#63) ---

def _catalog_with(tmp_path, **variant):
    """A copy of the fixture catalog whose `default` variant gets `variant` keys."""
    catalog = tmp_path / "cat"
    shutil.copytree(CATALOG, catalog)
    cfg = catalog / IMPL / "benchmark_config.json"
    data = json.loads(cfg.read_text())
    data["tests"][0]["default"].update(variant)
    cfg.write_text(json.dumps(data))
    return catalog


def _drive_catalog(catalog, tmp_path):
    out = tmp_path / "o"
    rc = run_http.main([str(catalog), IMPL, "--endpoint", "json", "--out", str(out),
                        "--date-delay", "0"], fetch=_fetch_from("json ok"))
    return rc, json.loads((out / "result.json").read_text()), (out / "raw.txt").read_text()


@pytest.mark.parametrize("override,reason", [
    ("/etc/passwd", "must be relative to the implementation directory"),
    ("/tmp/x.dockerfile", "must be relative to the implementation directory"),
    ("~/x.dockerfile", "must be relative to the implementation directory"),
    ("../stdlib-server/stdlib-server.dockerfile", "must not contain .. segments"),
    ("sub/../../x.dockerfile", "must not contain .. segments"),
    ("..", "must not contain .. segments"),
    ("a\\..\\b.dockerfile", "must not contain NUL or backslash"),
    ("a\u0000b", "must not contain NUL or backslash"),
    ("stdlib-server.dockerfile/", "must name a file, not a directory"),
    ("docker/", "must name a file, not a directory"),
    ("C:stdlib-server.dockerfile", "must be relative to the implementation directory"),
    ("c:evil.dockerfile", "must be relative to the implementation directory"),
    (".", "resolves outside the implementation directory"),
    ("./", "must name a file, not a directory"),
])
def test_an_unsafe_dockerfile_override_fails_before_docker_build(docker, tmp_path, override, reason):
    rc, doc, raw = _drive_catalog(_catalog_with(tmp_path, dockerfile=override), tmp_path)
    assert rc == 1 and doc["status"] == "failed" and reason in doc["reason"], doc
    assert raw.startswith("BENCH_VERIFY_FAIL endpoint=json dockerfile ")
    assert docker.calls == []  # no docker build, nothing started


def test_a_commonpath_error_counts_as_outside_and_fails_before_docker_build(docker, tmp_path, monkeypatch):
    # on Windows, os.path.commonpath raises ValueError for paths on different drives
    def boom(paths):
        raise ValueError("Paths don't have the same drive")
    monkeypatch.setattr(run_http.os.path, "commonpath", boom)
    rc, doc, _ = _drive_catalog(_catalog_with(tmp_path, dockerfile="stdlib-server.dockerfile"), tmp_path)
    assert rc == 1 and "resolves outside the implementation directory" in doc["reason"]
    assert docker.calls == []


def test_a_symlinked_dockerfile_that_escapes_fails_before_docker_build(docker, tmp_path):
    outside = tmp_path / "outside.dockerfile"
    outside.write_text("FROM scratch\n")
    catalog = _catalog_with(tmp_path, dockerfile="escape.dockerfile")
    (catalog / IMPL / "escape.dockerfile").symlink_to(outside)
    rc, doc, _ = _drive_catalog(catalog, tmp_path)
    assert rc == 1 and "resolves outside the implementation directory" in doc["reason"]
    assert docker.calls == []


def test_a_symlinked_directory_that_escapes_fails_before_docker_build(docker, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "x.dockerfile").write_text("FROM scratch\n")
    catalog = _catalog_with(tmp_path, dockerfile="linked/x.dockerfile")
    (catalog / IMPL / "linked").symlink_to(elsewhere, target_is_directory=True)
    rc, doc, _ = _drive_catalog(catalog, tmp_path)
    assert rc == 1 and "resolves outside the implementation directory" in doc["reason"]
    assert docker.calls == []


def test_a_framework_name_that_escapes_fails_before_docker_build(docker, tmp_path):
    # the default name is <framework>.dockerfile, and `framework` is catalog input too
    catalog = tmp_path / "cat"
    shutil.copytree(CATALOG, catalog)
    cfg = catalog / IMPL / "benchmark_config.json"
    data = json.loads(cfg.read_text())
    data["framework"] = "../../../../x"
    cfg.write_text(json.dumps(data))
    rc, doc, _ = _drive_catalog(catalog, tmp_path)
    assert rc == 1 and "must not contain .. segments" in doc["reason"]
    assert docker.calls == []


def test_a_valid_dockerfile_override_is_built_with_its_path_inside_the_directory(docker, tmp_path):
    catalog = _catalog_with(tmp_path, dockerfile="docker/custom.dockerfile")
    (catalog / IMPL / "docker").mkdir()
    (catalog / IMPL / "docker" / "custom.dockerfile").write_text("FROM scratch\n")
    rc, doc, _ = _drive_catalog(catalog, tmp_path)
    assert rc == 0 and doc["status"] == "verified"
    build = next(c for c in docker.calls if c[1] == "build")
    assert build[build.index("-f") + 1] == str(catalog / IMPL / "docker" / "custom.dockerfile")
    assert build[-1] == str(catalog / IMPL)


def test_a_symlink_that_stays_inside_the_directory_is_accepted(docker, tmp_path):
    catalog = _catalog_with(tmp_path, dockerfile="alias.dockerfile")
    (catalog / IMPL / "alias.dockerfile").symlink_to("stdlib-server.dockerfile")
    rc, doc, _ = _drive_catalog(catalog, tmp_path)
    assert rc == 0 and _kinds(docker)[0] == "build"


def test_a_missing_override_is_not_found_before_docker_build(docker, tmp_path):
    rc, doc, _ = _drive_catalog(_catalog_with(tmp_path, dockerfile="nope.dockerfile"), tmp_path)
    assert rc == 1 and doc["reason"] == "dockerfile not found: nope.dockerfile"
    assert docker.calls == []


@pytest.mark.parametrize("override", ["", 7, None, ["a"]])
def test_a_non_string_or_empty_override_falls_back_to_the_naming_rule(docker, tmp_path, override):
    # spec 011 R-3 naming: only a non-empty string overrides; anything else uses <framework>.dockerfile
    rc, doc, _ = _drive_catalog(_catalog_with(tmp_path, dockerfile=override), tmp_path)
    assert rc == 0
    build = next(c for c in docker.calls if c[1] == "build")
    assert build[build.index("-f") + 1].endswith("stdlib-server.dockerfile")


@pytest.mark.parametrize("argv,message", [
    (["--endpoint", "grpc"], "--endpoint"),
    (["--endpoint", "json", "--variant", "a b"], "invalid variant"),
    (["--endpoint", "json", "--build-timeout", "nan"], "--build-timeout"),
    (["--endpoint", "json", "--start-timeout", "0"], "--start-timeout"),
    (["--endpoint", "json", "--date-delay", "inf"], "--date-delay"),
    (["--endpoint", "json", "--variant", "nope"], "no test variant"),
])
def test_invalid_arguments_exit_before_docker(docker, tmp_path, argv, message):
    with pytest.raises(SystemExit, match=message):
        run_http.main([str(CATALOG), IMPL, *argv, "--out", str(tmp_path)])
    assert docker.calls == []


@pytest.mark.parametrize("impl", ["../x", "/etc", "Python/none", "Python\\..\\x"])
def test_implementation_directory_is_confined(docker, tmp_path, impl):
    with pytest.raises(SystemExit):
        run_http.main([str(CATALOG), impl, "--endpoint", "json", "--out", str(tmp_path)])
    assert docker.calls == []


def test_malformed_config_exits_with_message(docker, tmp_path):
    catalog = tmp_path / "cat"
    shutil.copytree(CATALOG, catalog)
    (catalog / IMPL / "benchmark_config.json").write_text("{")
    with pytest.raises(SystemExit, match="benchmark_config.json"):
        run_http.main([str(catalog), IMPL, "--endpoint", "json", "--out", str(tmp_path / "o")])


def test_bad_port_in_config_is_a_failure(docker, tmp_path):
    catalog = tmp_path / "cat"
    shutil.copytree(CATALOG, catalog)
    cfg = catalog / IMPL / "benchmark_config.json"
    data = json.loads(cfg.read_text())
    data["tests"][0]["default"]["port"] = "8080"
    cfg.write_text(json.dumps(data))
    rc = run_http.main([str(catalog), IMPL, "--endpoint", "json", "--out", str(tmp_path / "o")],
                       fetch=_fetch_from("json ok"))
    assert rc == 1 and docker.calls == []


def _opt(cmd, flag):
    return cmd[cmd.index(flag) + 1]


def _assert_isolated(cmd, memory, cpus, pids):
    """The options of spec 013: each assertion fails when its option is left out."""
    assert _opt(cmd, "--cap-drop") == "ALL"
    assert _opt(cmd, "--security-opt") == "no-new-privileges"
    assert "--read-only" in cmd
    tmpfs = [cmd[i + 1] for i, a in enumerate(cmd) if a == "--tmpfs"]
    assert tmpfs and all(t.startswith("/") and "size=" in t and "nosuid" in t for t in tmpfs)
    assert _opt(cmd, "--memory") == memory and _opt(cmd, "--memory-swap") == memory
    assert _opt(cmd, "--cpus") == cpus
    assert _opt(cmd, "--pids-limit") == pids
    assert "--privileged" not in cmd and "--network=host" not in cmd and "host" not in cmd


# --- Docker E2E: a real image, a real server (BENCH_E2E_DOCKER=1) ---

e2e = pytest.mark.skipif(os.environ.get("BENCH_E2E_DOCKER") != "1",
                         reason="set BENCH_E2E_DOCKER=1 (needs Docker)")


def _driver(out, endpoint, variant, *extra):
    return subprocess.run(
        [sys.executable, str(ROOT / "tools" / "run_http.py"), str(CATALOG), IMPL,
         "--endpoint", endpoint, "--variant", variant, "--out", str(out), *extra],
        capture_output=True, text=True)


def _left_over():
    ps = subprocess.run(["docker", "ps", "-aq", "--filter", "name=bench-http-"],
                        capture_output=True, text=True)
    nets = subprocess.run(["docker", "network", "ls", "-q", "--filter", "name=bench-http-"],
                          capture_output=True, text=True)
    return ps.stdout.split() + nets.stdout.split()


@e2e
@pytest.mark.parametrize("endpoint", ["json", "plaintext"])
def test_e2e_correct_implementation_is_verified(tmp_path, endpoint):
    run = _driver(tmp_path, endpoint, "default", "--date-delay", "1.1")
    assert run.returncode == 0, run.stdout + run.stderr
    doc = json.loads((tmp_path / "result.json").read_text())
    assert doc["status"] == "verified" and "mean" not in run.stdout
    assert (tmp_path / "raw.txt").read_text().startswith(f"BENCH_VERIFY_OK endpoint={endpoint} ")
    assert _left_over() == []


@e2e
def test_e2e_wrong_body_fails(tmp_path):
    run = _driver(tmp_path, "json", "wrong", "--date-delay", "1.1")
    assert run.returncode == 1
    doc = json.loads((tmp_path / "result.json").read_text())
    assert doc["status"] == "failed" and "Hello, World!" in doc["reason"]
    assert (tmp_path / "raw.txt").read_text().startswith("BENCH_VERIFY_FAIL endpoint=json ")
    assert _left_over() == []


@e2e
def test_e2e_declared_stage_b_endpoint_is_unsupported_and_builds_nothing(tmp_path):
    run = _driver(tmp_path, "db", "default")
    assert run.returncode == 1
    assert json.loads((tmp_path / "result.json").read_text())["status"] == "unsupported"


@e2e
def test_e2e_closed_port_fails_and_leaves_no_container(tmp_path):
    run = _driver(tmp_path, "json", "bad-port", "--start-timeout", "3")
    assert run.returncode == 1
    doc = json.loads((tmp_path / "result.json").read_text())
    assert doc["reason"] == "no HTTP response on port 9090 within 3 s"
    assert _left_over() == []


@e2e
def test_e2e_the_service_container_is_isolated(tmp_path):
    """The `probe` variant serves the right body only if, inside the container, there are
    no capabilities, no-new-privileges is set, the root is read-only, memory, CPU and pids
    are limited, there is no default route and no outbound connection or DNS works."""
    run = _driver(tmp_path, "json", "probe", "--date-delay", "1.1")
    assert run.returncode == 0, run.stdout + run.stderr
    doc = json.loads((tmp_path / "result.json").read_text())
    assert doc["status"] == "verified", doc
    assert _left_over() == []


@e2e
def test_e2e_the_probe_detects_every_omission_on_an_unisolated_container(tmp_path):
    """Negative control: the same image under a plain `docker run` fails the checks, so
    the isolated run above passing means something."""
    built = subprocess.run(
        ["docker", "build", "-q", "-t", "bench-catalog/probe-control:local", "-f",
         str(CATALOG / IMPL / "stdlib-server-probe.dockerfile"), str(CATALOG / IMPL)],
        capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    plain = subprocess.run(["docker", "run", "--rm", "bench-catalog/probe-control:local",
                            "python3", "/app/server.py", "--probe"], capture_output=True, text=True)
    failing = set(json.loads(plain.stdout))
    assert {"capabilities", "no-new-privileges", "root-not-read-only", "memory-limit",
            "pids-limit", "cpu-limit", "default-route"} <= failing, failing
    # one option at a time: leaving out any single option of the policy shows up
    base = ["docker", "run", "--rm", "--network", "none", "--cap-drop", "ALL", "--security-opt",
            "no-new-privileges", "--read-only", "--tmpfs", "/tmp", "--memory", "256m",
            "--cpus", "1", "--pids-limit", "100"]
    tail = ["bench-catalog/probe-control:local", "python3", "/app/server.py", "--probe"]
    full = subprocess.run(base + tail, capture_output=True, text=True)
    assert json.loads(full.stdout) == [], full.stdout + full.stderr
    for flags, expected in ((["--cap-drop", "ALL"], "capabilities"),
                            (["--security-opt", "no-new-privileges"], "no-new-privileges"),
                            (["--read-only"], "root-not-read-only"),
                            (["--memory", "256m"], "memory-limit"),
                            (["--pids-limit", "100"], "pids-limit"),
                            (["--cpus", "1"], "cpu-limit")):
        trimmed = list(base)
        for j in range(len(trimmed)):
            if trimmed[j:j + len(flags)] == flags:
                del trimmed[j:j + len(flags)]
                break
        out = subprocess.run(trimmed + tail, capture_output=True, text=True)
        assert expected in json.loads(out.stdout), (flags, out.stdout, out.stderr)



@e2e
def test_e2e_the_service_cannot_reach_a_host_listener_or_the_bridge(tmp_path):
    """Regression of the review of PR #69: on an internal network the bridge's host-side
    address used to reach anything the host (or Docker VM) listens on at 0.0.0.0."""
    sys.path.insert(0, str(ROOT / "tools"))
    import http_runtime
    run_id = os.urandom(6).hex()
    net, svc, host = f"bench-http-net-t{run_id}", f"bench-http-t{run_id}", f"bench-http-t{run_id}-host"
    port = "19999"
    image = "python:3.12.11-slim-bookworm"
    try:
        assert subprocess.run(["docker", "run", "-d", "--rm", "--name", host, "--network", "host",
                               image, "python3", "-m", "http.server", port, "--bind", "0.0.0.0"],
                              capture_output=True).returncode == 0
        assert subprocess.run(http_runtime.network_create_args(net), capture_output=True).returncode == 0
        args = http_runtime.service_args(svc, image, net, http_runtime.Limits())
        args = args[:-1] + [image, "sleep", "60"]
        assert subprocess.run(args, capture_output=True).returncode == 0
        probe = (
            "import socket,ipaddress,json\n"
            "me=socket.gethostbyname(socket.gethostname())\n"
            "net=ipaddress.ip_network(me+'/16',strict=False)\n"
            "targets=[str(net.network_address+1),str(net.network_address+2),'172.17.0.1',"
            "'192.168.65.254','169.254.169.254']\n"
            "out={}\n"
            "for ip in targets:\n"
            "    if ip==me: continue\n"
            "    try:\n"
            "        socket.create_connection((ip," + port + "),timeout=2).close(); out[ip]='open'\n"
            "    except OSError as e: out[ip]=e.errno\n"
            "print(json.dumps(out))\n")
        done = subprocess.run(["docker", "exec", svc, "python3", "-c", probe], capture_output=True, text=True)
        reached = {ip: v for ip, v in json.loads(done.stdout).items() if v == "open"}
        assert reached == {}, reached
    finally:
        subprocess.run(["docker", "rm", "-f", svc, host], capture_output=True)
        subprocess.run(["docker", "network", "rm", net], capture_output=True)
    assert _left_over() == []


@e2e
def test_e2e_a_created_but_never_started_container_is_removed():
    sys.path.insert(0, str(ROOT / "tools"))
    import docker_util
    name = f"bench-http-t{os.urandom(6).hex()}-fwd"
    assert subprocess.run(["docker", "create", "--rm", "--name", name, "python:3.12.11-slim-bookworm",
                           "true"], capture_output=True).returncode == 0
    docker_util.remove_container(name)
    assert _left_over() == []


@e2e
def test_e2e_sigterm_leaves_no_container_or_network(tmp_path):
    import signal
    import time
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "tools" / "run_http.py"), str(CATALOG), IMPL, "--endpoint", "json",
         "--variant", "bad-port", "--start-timeout", "60", "--out", str(tmp_path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        for _ in range(240):  # wait until the forwarder exists, i.e. everything is up
            ps = subprocess.run(["docker", "ps", "-q", "--filter", "name=bench-http-.*-fwd"],
                                capture_output=True, text=True)
            if ps.stdout.strip():
                break
            time.sleep(0.5)
        else:
            raise AssertionError("the containers never started")
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=90) == 128 + signal.SIGTERM
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.communicate()
    assert _left_over() == []



def _volumes():
    return set(subprocess.run(["docker", "volume", "ls", "-q"], capture_output=True,
                              text=True).stdout.split())


@e2e
@pytest.mark.parametrize("variant,expected_rc", [("volume", 0), ("volume-wrong", 1)])
def test_e2e_a_declared_volume_is_a_bounded_tmpfs_and_no_volume_is_left(tmp_path, variant, expected_rc):
    """The `volume` variant's Dockerfile declares VOLUME /data. Its server answers the right
    body only if /data is a tmpfs of at most 64 MiB, a write past that fails, and the
    root stays read-only (spec 013 R-10). No Docker volume may remain afterwards."""
    before = _volumes()
    run = _driver(tmp_path, "json", variant, "--date-delay", "1.1")
    assert run.returncode == expected_rc, run.stdout + run.stderr
    doc = json.loads((tmp_path / "result.json").read_text())
    if expected_rc == 0:
        assert doc["status"] == "verified", doc
    else:
        assert doc["status"] == "failed" and "Hello, World!" in doc["reason"]
    assert _volumes() - before == set()
    assert _left_over() == []


@e2e
def test_e2e_without_the_policy_the_volume_is_disk_backed_and_leaks(tmp_path):
    """Negative control for the test above: a plain run of the same image gets an unbounded
    ext4/overlay /data, and `docker rm -f` without -v leaves the anonymous volume."""
    image = "bench-catalog/volume-control:local"
    built = subprocess.run(["docker", "build", "-q", "-t", image, "-f",
                            str(CATALOG / IMPL / "stdlib-server-volume.dockerfile"), str(CATALOG / IMPL)],
                           capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    name = f"bench-http-t{os.urandom(6).hex()}"
    before = _volumes()
    try:
        done = subprocess.run(["docker", "run", "--name", name, image, "python3", "/app/server.py",
                               "--volume-check"], capture_output=True, text=True)
        assert json.loads(done.stdout)["ok"] is False, done.stdout
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
        leaked = _volumes() - before
        assert leaked, "a plain run is expected to leave an anonymous volume"
    finally:
        subprocess.run(["docker", "rm", "-fv", name], capture_output=True)
        for v in _volumes() - before:
            subprocess.run(["docker", "volume", "rm", v], capture_output=True)
    assert _volumes() - before == set()


@e2e
def test_e2e_sigterm_with_a_declared_volume_leaves_no_volume(tmp_path):
    import signal
    import time
    before = _volumes()
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "tools" / "run_http.py"), str(CATALOG), IMPL, "--endpoint", "json",
         "--variant", "volume-bad-port", "--start-timeout", "60", "--out", str(tmp_path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        for _ in range(240):
            ps = subprocess.run(["docker", "ps", "-q", "--filter", "name=bench-http-.*-fwd"],
                                capture_output=True, text=True)
            if ps.stdout.strip():
                break
            time.sleep(0.5)
        else:
            raise AssertionError("the containers never started")
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=90) == 128 + signal.SIGTERM
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.communicate()
    assert _left_over() == [] and _volumes() - before == set()



@e2e
def test_e2e_an_image_that_ships_files_at_a_volume_fails_before_running(tmp_path):
    """spec 013 R-10: the image's /data/config/settings.txt would be hidden by the empty
    tmpfs, so the cell fails with an actionable reason before the service starts, and no
    container (the never-started seed check included), network or volume is left."""
    before = _volumes()
    run = _driver(tmp_path, "json", "volume-seeded")
    assert run.returncode == 1, run.stdout + run.stderr
    doc = json.loads((tmp_path / "result.json").read_text())
    assert doc["status"] == "failed"
    assert doc["reason"].startswith("image ships files at VOLUME /data; "), doc["reason"]
    assert "Move them outside the VOLUME path" in doc["reason"]
    assert _volumes() - before == set() and _left_over() == []


@e2e
def test_e2e_the_seed_check_sees_image_files_and_runs_nothing(tmp_path):
    image = "bench-catalog/seed-control:local"
    built = subprocess.run(["docker", "build", "-q", "-t", image, "-f",
                            str(CATALOG / IMPL / "stdlib-server-volume-seeded.dockerfile"),
                            str(CATALOG / IMPL)], capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    name = f"bench-http-t{os.urandom(6).hex()}-seed"
    before = _volumes()
    try:
        assert run_http.seeded_volumes(name, image, ["/data", "/app", "/nothing-here"]) == [
            ("/data", 1), ("/app", 1)]
        state = subprocess.run(["docker", "inspect", "--format", "{{.State.Status}}", name],
                               capture_output=True, text=True).stdout.strip()
        assert state == "created"  # never started: no catalog code ran
        assert _volumes() - before == set()  # the tmpfs mounts stop Docker creating volumes
    finally:
        subprocess.run(["docker", "rm", "-fv", name], capture_output=True)
    assert _left_over() == []



@e2e
@pytest.mark.parametrize("mode,expected", [
    ("fail", "docker cp of VOLUME /data for the seed check failed (exit 1): shim: daemon unavailable"),
    ("garbage", "docker cp of VOLUME /data for the seed check returned an unreadable tar"),
])
def test_e2e_a_broken_docker_cp_fails_closed_with_no_leftovers(tmp_path, mode, expected):
    """Regression for the review of PR #69: a `docker cp` that fails or returns garbage
    used to count as "nothing seeded", so a seeded image could run. Real Docker for
    everything except `docker cp`, which a PATH shim breaks."""
    import shutil as _sh
    real = _sh.which("docker")
    shim = tmp_path / "bin"
    shim.mkdir()
    (shim / "docker").write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = cp ]; then\n'
        + ('  echo "shim: daemon unavailable" >&2; exit 1\n' if mode == "fail"
           else '  printf "not a tar stream at all"; exit 0\n')
        + "fi\n"
        f'exec "{real}" "$@"\n')
    (shim / "docker").chmod(0o755)
    before = _volumes()
    env = dict(os.environ, PATH=f"{shim}:{os.environ['PATH']}")
    run = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "run_http.py"), str(CATALOG), IMPL, "--endpoint", "json",
         "--variant", "volume-seeded", "--out", str(tmp_path / "o")], capture_output=True, text=True, env=env)
    assert run.returncode == 1, run.stdout + run.stderr
    doc = json.loads((tmp_path / "o" / "result.json").read_text())
    assert doc["status"] == "failed" and doc["reason"].startswith(expected), doc["reason"]
    assert _left_over() == [] and _volumes() - before == set()


@e2e
def test_e2e_empty_directories_at_a_volume_are_not_seeded(tmp_path):
    image = "bench-catalog/seed-dirs:local"
    ctx = tmp_path / "ctx"
    ctx.mkdir()
    (ctx / "Dockerfile").write_text("FROM python:3.12.11-slim-bookworm\n"
                                    "RUN mkdir -p /data/logs/old /data/cache\nVOLUME /data\n")
    assert subprocess.run(["docker", "build", "-q", "-t", image, str(ctx)], capture_output=True).returncode == 0
    name = f"bench-http-t{os.urandom(6).hex()}-seed"
    before = _volumes()
    try:
        assert run_http.seeded_volumes(name, image, ["/data"]) == []
    finally:
        subprocess.run(["docker", "rm", "-fv", name], capture_output=True)
        subprocess.run(["docker", "rmi", "-f", image], capture_output=True)
    assert _left_over() == [] and _volumes() - before == set()



def _build(tmp_path, tag, dockerfile):
    ctx = tmp_path / tag.replace("/", "_").replace(":", "_")
    ctx.mkdir()
    (ctx / "Dockerfile").write_text(dockerfile)
    done = subprocess.run(["docker", "build", "-q", "-t", tag, str(ctx)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


@e2e
@pytest.mark.parametrize("dockerfile,volumes,expected", [
    ("RUN mkdir /real && echo seed > /real/f && ln -s /real /data\nVOLUME /data\n",
     ["/data"], "VOLUME /data is a symlink in the image"),
    ("RUN echo seed > /real-file && ln -s /real-file /data\nVOLUME /data\n",
     ["/data"], "VOLUME /data is a symlink in the image"),
    ("RUN mkdir -p /real-srv/data && echo seed > /real-srv/data/f && ln -s /real-srv /srv2\nVOLUME /srv2/data\n",
     ["/srv2/data"], None),  # a symlinked parent is followed by docker cp: the file is seen
])
def test_e2e_symlinked_volume_paths_are_caught(tmp_path, dockerfile, volumes, expected):
    image = f"bench-catalog/seed-link-{os.urandom(3).hex()}:local"
    _build(tmp_path, image, "FROM python:3.12.11-slim-bookworm\n" + dockerfile)
    name = f"bench-http-t{os.urandom(6).hex()}-seed"
    before = _volumes()
    try:
        if expected:
            with pytest.raises(run_http._Step, match=expected):
                run_http.seeded_volumes(name, image, volumes)
        else:
            assert run_http.seeded_volumes(name, image, volumes) == [(volumes[0], 1)]
        inspect = subprocess.run(["docker", "inspect", "--format", "{{.State.Status}} {{.HostConfig.NetworkMode}}",
                                  name], capture_output=True, text=True).stdout.split()
        assert inspect == ["created", "none"]  # never started, no network
    finally:
        subprocess.run(["docker", "rm", "-fv", name], capture_output=True)
        subprocess.run(["docker", "rmi", "-f", image], capture_output=True)
    assert _left_over() == [] and _volumes() - before == set()


@e2e
def test_e2e_a_symlinked_volume_fails_the_cell_before_running_with_no_leftovers(tmp_path):
    catalog = tmp_path / "cat"
    shutil.copytree(CATALOG, catalog)
    impl = catalog / IMPL
    (impl / "stdlib-server-default.dockerfile").unlink(missing_ok=True)
    (impl / "stdlib-server.dockerfile").write_text(
        "FROM python:3.12.11-slim-bookworm\nCOPY server.py /app/server.py\n"
        "RUN mkdir /real && echo seed > /real/f && ln -s /real /data\nVOLUME /data\n"
        'CMD ["python3", "/app/server.py"]\n')
    before = _volumes()
    run = subprocess.run([sys.executable, str(ROOT / "tools" / "run_http.py"), str(catalog), IMPL,
                          "--endpoint", "json", "--out", str(tmp_path / "o")], capture_output=True, text=True)
    assert run.returncode == 1, run.stdout + run.stderr
    doc = json.loads((tmp_path / "o" / "result.json").read_text())
    assert doc["reason"].startswith("seed check of VOLUME /data: VOLUME /data is a symlink"), doc["reason"]
    assert _left_over() == [] and _volumes() - before == set()


@e2e
def test_e2e_sigterm_during_a_slow_seed_copy_stops_quickly_with_no_leftovers(tmp_path):
    """issue #72: SIGTERM while `docker cp` streams. A PATH shim makes `docker cp` emit one
    directory header and then stall; everything else is the real Docker."""
    import shutil as _sh
    import signal
    import time
    real = _sh.which("docker")
    shim = tmp_path / "bin"
    shim.mkdir()
    header = _header("data", "dir")
    (tmp_path / "head.bin").write_bytes(header)
    (shim / "docker").write_text(
        "#!/bin/sh\n"
        'if [ "$1" = cp ]; then\n'
        f'  cat "{tmp_path / "head.bin"}"; exec sleep 120\n'
        "fi\n"
        f'exec "{real}" "$@"\n')
    (shim / "docker").chmod(0o755)
    before = _volumes()
    env = dict(os.environ, PATH=f"{shim}:{os.environ['PATH']}")
    proc = subprocess.Popen([sys.executable, str(ROOT / "tools" / "run_http.py"), str(CATALOG), IMPL,
                             "--endpoint", "json", "--variant", "volume-seeded", "--out", str(tmp_path / "o")],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    try:
        for _ in range(240):
            ps = subprocess.run(["docker", "ps", "-aq", "--filter", "name=bench-http-.*-seed"],
                                capture_output=True, text=True)
            if ps.stdout.strip():
                break
            time.sleep(0.5)
        else:
            raise AssertionError("the seed check never started")
        time.sleep(1)
        proc.send_signal(signal.SIGTERM)
        started = time.monotonic()
        assert proc.wait(timeout=30) == 128 + signal.SIGTERM
        assert time.monotonic() - started < 10
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.communicate()
    assert _left_over() == [] and _volumes() - before == set()
