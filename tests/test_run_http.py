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
                            fail_on=None)

    def fake(cmd, **kw):
        state.calls.append(cmd)
        if cmd[0] != "docker":
            raise AssertionError(cmd)
        if cmd[1] == state.timeout_on:
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        rc = {"build": state.build_rc, "run": state.run_rc}.get(cmd[1], 0)
        op = " ".join(cmd[1:3]) if cmd[1] == "network" else cmd[1]
        if op == state.fail_on:
            rc = 1
        return SimpleNamespace(returncode=rc, stdout="", stderr="")

    monkeypatch.setattr(run_http.subprocess, "run", fake)
    monkeypatch.setattr(run_http, "wait_until_serving",
                        lambda url, accept, fetch, timeout, **k: state.port_open)
    return state


def _drive(tmp_path, *extra, fetch=None, endpoint="json", variant="default"):
    argv = [str(CATALOG), IMPL, "--endpoint", endpoint, "--variant", variant,
            "--out", str(tmp_path), "--date-delay", "0", *extra]
    rc = run_http.main(argv, fetch=fetch or _fetch_from("json ok"))
    return rc, json.loads((tmp_path / "result.json").read_text()), (tmp_path / "raw.txt").read_text()


def _kinds(state):
    """`build`, `network create`, `run`, `create`, `network connect`, `start`, `kill`, `network rm`."""
    return [" ".join(c[1:3]) if c[1] == "network" else c[1] for c in state.calls]


FULL = ["build", "network create", "run", "create", "network connect", "start",
        "kill", "kill", "network rm"]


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
    assert ["docker", "kill", name] in docker.calls and ["docker", "kill", forwarder] in docker.calls
    network = run[run.index("--network") + 1]
    assert ["docker", "network", "rm", network] in docker.calls


def test_containers_are_killed_before_the_network_is_removed(docker, tmp_path):
    _drive(tmp_path)
    kinds = _kinds(docker)
    assert kinds.index("network rm") > max(i for i, k in enumerate(kinds) if k == "kill")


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
    assert _kinds(docker) == ["build", "network create", "run", "kill", "network rm"]


@pytest.mark.parametrize("step,kinds", [
    ("network create", ["build", "network create", "network rm"]),
    ("create", ["build", "network create", "run", "create", "kill", "kill", "network rm"]),
    ("start", ["build", "network create", "run", "create", "network connect", "start",
               "kill", "kill", "network rm"]),
])
def test_a_failing_docker_step_fails_the_cell_and_cleans_up(docker, tmp_path, step, kinds):
    docker.fail_on = step
    rc, doc, raw = _drive(tmp_path)
    assert rc == 1 and doc["status"] == "failed" and raw.startswith("BENCH_VERIFY_FAIL endpoint=json ")
    assert _kinds(docker) == kinds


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
