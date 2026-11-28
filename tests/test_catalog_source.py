import copy
import json
import os
import pathlib
import subprocess
import sys
import types

import pytest

from toolset.utils import catalog_source as cs
from toolset.utils import merge_results
from toolset.utils.benchmark_config import BenchmarkConfig

ROOT = pathlib.Path(__file__).parent.parent
SHA_A = "a" * 40
SHA_B = "b" * 40


def _git(cwd, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null",
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                          text=True, env=env).stdout.strip()


@pytest.fixture(autouse=True)
def _git_env(monkeypatch):
    # tests create commits: never sign them, whatever the developer's git config says
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")


def _repo(path, files=None):
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    for name, text in (files or {"README.md": "x\n"}).items():
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "init")
    return _git(path, "rev-parse", "HEAD")


def _lock(commit=SHA_A, **over):
    entry = {"id": "ssg", "repository": "https://github.com/BenchCommons/catalog-ssg",
             "commit": commit, "contract": "built-in", "testTypes": ["datarate"], "runnable": True}
    entry.update(over)
    return {"schemaVersion": 1, "default": "ssg", "catalogs": [entry]}


# --- the lock format (spec 012 R-2, R-3) ---

def test_the_committed_lock_is_valid_and_ssg_is_the_only_runnable_catalog():
    lock = cs.load_lock()
    assert cs.validate_lock(lock) == []
    assert [e["id"] for e in lock["catalogs"] if e["runnable"]] == ["ssg"]
    assert lock["default"] == "ssg"
    # the commit the frameworks/ submodule was pinned to before spec 012
    assert cs.get_entry(lock, "ssg")["commit"] == "0012b37935310768134516f45f3c21c160f8a767"


def test_every_committed_commit_is_a_full_sha():
    for e in cs.load_lock()["catalogs"]:
        assert len(e["commit"]) == 40 and set(e["commit"]) <= set("0123456789abcdef")


@pytest.mark.parametrize("mutate,fragment", [
    (lambda d: d["catalogs"][0].update(commit="main"), "commit"),
    (lambda d: d["catalogs"][0].update(commit="a" * 39), "commit"),
    (lambda d: d["catalogs"][0].update(commit="A" * 40), "commit"),
    (lambda d: d["catalogs"][0].update(repository="https://example.com/x/catalog-ssg"), "repository"),
    (lambda d: d["catalogs"][0].update(repository="https://github.com/other/catalog-ssg"), "repository"),
    (lambda d: d["catalogs"][0].update(repository="git@github.com:BenchCommons/catalog-ssg"), "repository"),
    (lambda d: d["catalogs"][0].update(id="nope"), "id"),
    (lambda d: d.update(schemaVersion=2), "schemaVersion"),
    (lambda d: d["catalogs"][0].update(extra=1), "extra"),
    (lambda d: d["catalogs"][0].pop("commit"), "commit"),
    (lambda d: d["catalogs"].append(copy.deepcopy(d["catalogs"][0])), "duplicate catalog id"),
    (lambda d: d["catalogs"][0].update(testTypes=["algorithm"]), "not runnable by ./ssgberk"),
    (lambda d: d["catalogs"][0].update(testTypes=[]), "at least one test type"),
    (lambda d: d["catalogs"][0].update(contract="none"), "contract"),
    (lambda d: d["catalogs"][0].update(runnable=False), "needs a reason"),
    (lambda d: d["catalogs"][0].update(runnable=False, reason="x"), "is not runnable"),
    (lambda d: d.update(default="algorithms"), "default"),
])
def test_invalid_locks_are_rejected(mutate, fragment):
    doc = _lock()
    mutate(doc)
    problems = cs.validate_lock(doc)
    assert problems and any(fragment in p for p in problems), problems


def test_built_in_contract_needs_a_built_in_manifest():
    doc = _lock(id="algorithms", repository="https://github.com/BenchCommons/catalog-algorithms")
    doc["default"] = "algorithms"
    assert any("no built-in manifest" in p for p in cs.validate_lock(doc))


def test_load_lock_reports_unreadable_and_invalid(tmp_path):
    with pytest.raises(cs.CatalogError, match="cannot read JSON"):
        cs.load_lock(str(tmp_path / "missing.json"))
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(_lock(commit="main")))
    with pytest.raises(cs.CatalogError, match="commit"):
        cs.load_lock(str(bad))


def test_unknown_and_unrunnable_catalogs_are_named():
    lock = cs.load_lock()
    with pytest.raises(cs.CatalogError, match="not in catalogs.lock.json"):
        cs.get_entry(lock, "nope")
    with pytest.raises(cs.CatalogError, match="locked but not runnable: No catalog.json"):
        cs.require_runnable(cs.get_entry(lock, "algorithms"))


# --- materialize and verify against a real (local) git remote ---

def _locked(commit):
    return _lock(commit=commit)


def test_materialize_checks_out_exactly_the_locked_commit(tmp_path):
    remote = tmp_path / "remote"
    first = _repo(remote)
    (remote / "later.txt").write_text("moves the branch\n")
    _git(remote, "add", "-A")
    _git(remote, "commit", "-q", "-m", "later")
    dest = tmp_path / "out" / "ssg"
    path = cs.materialize(_locked(first), "ssg", str(dest), remote=str(remote))
    assert path == str(dest)
    assert cs.checkout_state(str(dest)) == (first, False)
    assert not (dest / "later.txt").exists()
    assert cs.verify(_locked(first), "ssg", str(dest)) == []


def test_materialize_reuses_a_clean_checkout_without_the_network(tmp_path):
    remote = tmp_path / "remote"
    sha = _repo(remote)
    dest = tmp_path / "ssg"
    cs.materialize(_locked(sha), "ssg", str(dest), remote=str(remote))
    # a remote that cannot be reached is not used when HEAD is already the locked commit
    assert cs.materialize(_locked(sha), "ssg", str(dest), remote=str(tmp_path / "gone")) == str(dest)


def test_materialize_unknown_commit_fails_and_nothing_is_claimed(tmp_path):
    remote = tmp_path / "remote"
    _repo(remote)
    with pytest.raises(cs.CatalogError, match="cannot fetch"):
        cs.materialize(_locked(SHA_B), "ssg", str(tmp_path / "ssg"), remote=str(remote))


def test_materialize_missing_source_fails(tmp_path):
    with pytest.raises(cs.CatalogError, match="cannot fetch"):
        cs.materialize(_locked(SHA_B), "ssg", str(tmp_path / "ssg"), remote=str(tmp_path / "none"))


def test_materialize_recovers_from_an_interrupted_fetch(tmp_path):
    remote = tmp_path / "remote"
    sha = _repo(remote)
    dest = tmp_path / "ssg"
    with pytest.raises(cs.CatalogError, match="cannot fetch"):
        cs.materialize(_locked(sha), "ssg", str(dest), remote=str(tmp_path / "offline"))
    assert os.listdir(dest) == [".git"]  # the failed attempt left an unborn repository
    assert cs.materialize(_locked(sha), "ssg", str(dest), remote=str(remote)) == str(dest)
    assert cs.checkout_state(str(dest)) == (sha, False)


def test_materialize_never_touches_foreign_or_modified_directories(tmp_path):
    remote = tmp_path / "remote"
    sha = _repo(remote)
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "mine.txt").write_text("keep\n")
    with pytest.raises(cs.CatalogError, match="not a git checkout"):
        cs.materialize(_locked(sha), "ssg", str(foreign), remote=str(remote))
    assert (foreign / "mine.txt").read_text() == "keep\n"

    other = tmp_path / "other"
    _repo(other)
    (other / "README.md").write_text("changed\n")
    with pytest.raises(cs.CatalogError, match="uncommitted changes"):
        cs.materialize(_locked(sha), "ssg", str(other), remote=str(remote))
    assert (other / "README.md").read_text() == "changed\n"


def test_materialize_moves_a_clean_checkout_to_the_locked_commit(tmp_path):
    remote = tmp_path / "remote"
    sha = _repo(remote)
    stale = tmp_path / "stale"
    _repo(stale, {"other.txt": "o\n"})
    # same repository history is not required: the lock decides, and the commit is verified
    with pytest.raises(cs.CatalogError):
        cs.materialize(_locked(SHA_B), "ssg", str(stale), remote=str(remote))
    assert cs.materialize(_locked(sha), "ssg", str(stale), remote=str(remote)) == str(stale)
    assert cs.checkout_state(str(stale))[0] == sha


def test_verify_reports_wrong_commit_dirty_and_not_a_checkout(tmp_path):
    repo = tmp_path / "r"
    sha = _repo(repo)
    assert cs.verify(_locked(sha), "ssg", str(repo)) == []
    assert any("lock pins" in p for p in cs.verify(_locked(SHA_B), "ssg", str(repo)))
    (repo / "README.md").write_text("dirty\n")
    assert any("uncommitted" in p for p in cs.verify(_locked(sha), "ssg", str(repo)))
    plain = tmp_path / "plain"
    plain.mkdir()
    assert any("not the top level of a git checkout" in p
               for p in cs.verify(_locked(sha), "ssg", str(plain)))


def test_a_folder_inside_another_repo_does_not_report_the_parents_commit(tmp_path):
    parent = tmp_path / "parent"
    _repo(parent)
    (parent / "frameworks").mkdir()
    assert cs.checkout_state(str(parent / "frameworks")) == (None, None)


# --- manifest and preflight (spec 012 R-6) ---

def test_built_in_manifest_for_a_catalog_without_catalog_json(tmp_path):
    manifest, source = cs.load_manifest(str(tmp_path))
    assert source == "built-in" and manifest["name"] == "ssg" and manifest["testTypes"] == ["datarate"]
    with pytest.raises(cs.CatalogError, match="no built-in manifest for 'algorithms'"):
        cs.load_manifest(str(tmp_path), "algorithms")


def test_a_catalog_with_an_unsupported_test_type_is_refused():
    algorithms = str(ROOT / "tests/fixtures/catalogs/algorithms")
    with pytest.raises(cs.CatalogError, match="test type 'algorithm', which ./ssgberk cannot run"):
        cs.preflight(algorithms)


def test_a_catalog_with_an_unsupported_contract_version_is_refused(tmp_path):
    manifest = json.loads((ROOT / "tests/fixtures/catalogs/ssg-mini/catalog.json").read_text())
    manifest["contractVersion"] = 2
    (tmp_path / "catalog.json").write_text(json.dumps(manifest))
    with pytest.raises(cs.CatalogError, match="contractVersion 2 is outside the supported range"):
        cs.load_manifest(str(tmp_path))


def test_the_manifest_name_must_match_the_requested_catalog():
    ssg_mini = str(ROOT / "tests/fixtures/catalogs/ssg-mini")
    assert cs.load_manifest(ssg_mini, "ssg")[1] == "catalog.json"
    with pytest.raises(cs.CatalogError, match="names 'ssg', not 'algorithms'"):
        cs.load_manifest(ssg_mini, "algorithms")


def test_preflight_refuses_an_unrunnable_locked_id_and_a_missing_directory(tmp_path):
    with pytest.raises(cs.CatalogError, match="locked but not runnable"):
        cs.preflight(str(tmp_path), "algorithms")
    with pytest.raises(cs.CatalogError, match="does not exist"):
        cs.preflight(str(tmp_path / "nope"))
    with pytest.raises(cs.CatalogError, match="not in catalogs.lock.json"):
        cs.preflight(str(tmp_path), "nope")


def _ssg_with_index(tmp_path, check):
    root = tmp_path / "ssg"
    shutil_tree = ROOT / "tests/fixtures/catalogs/ssg-mini"
    import shutil
    shutil.copytree(shutil_tree, root)
    manifest = json.loads((root / "catalog.json").read_text())
    manifest["index"]["check"] = check
    (root / "catalog.json").write_text(json.dumps(manifest))
    return str(root)


def test_stale_index_fails_with_a_diagnostic_and_can_be_skipped(tmp_path):
    root = _ssg_with_index(tmp_path, "echo index is older than the sources >&2; exit 3")
    with pytest.raises(cs.CatalogError, match="stale index: `.*` exited 3: index is older than the sources"):
        cs.preflight(root, "ssg")
    assert cs.preflight(root, "ssg", skip_index=True)["name"] == "ssg"


def test_current_index_passes_and_a_missing_index_file_is_stale(tmp_path):
    root = _ssg_with_index(tmp_path, "true")
    assert cs.preflight(root, "ssg")["name"] == "ssg"
    os.remove(os.path.join(root, "generators.json"))
    with pytest.raises(cs.CatalogError, match="stale index: generators.json not found"):
        cs.preflight(root, "ssg")


# --- provenance (spec 012 R-8) ---

def test_describe_locked_dirty_and_unlocked(tmp_path, monkeypatch):
    repo = tmp_path / "ssg"
    sha = _repo(repo)
    lock = tmp_path / "lock.json"
    lock.write_text(json.dumps(_locked(sha)))
    got = cs.describe(str(repo), "ssg", str(lock))
    assert got == {"name": "ssg", "commit": sha, "contractVersion": 1, "lock": "locked",
                   "lockedCommit": sha, "dirty": False}
    (repo / "README.md").write_text("local edit\n")
    assert cs.describe(str(repo), "ssg", str(lock))["lock"] == "dirty"
    assert cs.describe(str(repo), "ssg", str(lock))["dirty"] is True
    lock.write_text(json.dumps(_locked(SHA_B)))
    other = cs.describe(str(repo), "ssg", str(lock))
    assert other["lock"] == "unlocked" and other["commit"] == sha and other["lockedCommit"] == SHA_B


def test_describe_records_the_actual_commit_not_the_lock(tmp_path):
    repo = tmp_path / "ssg"
    sha = _repo(repo)
    lock = tmp_path / "lock.json"
    lock.write_text(json.dumps(_locked(SHA_A)))
    assert cs.describe(str(repo), "ssg", str(lock))["commit"] == sha


def test_describe_without_a_checkout_or_lock_is_unlocked_and_never_raises(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    got = cs.describe(str(plain), None, str(tmp_path / "no-lock.json"))
    assert got["lock"] == "unlocked" and got["commit"] is None and got["dirty"] is None
    assert got["name"] == "ssg" and got["contractVersion"] == 1
    assert cs.describe(str(tmp_path / "missing"))["lock"] == "unlocked"


def test_describe_takes_name_and_contract_from_catalog_json():
    got = cs.describe(str(ROOT / "tests/fixtures/catalogs/algorithms"))
    assert got["name"] == "algorithms" and got["contractVersion"] == 1


# --- toolset wiring: --catalog-dir, lang_root, results.json (spec 012 R-4, R-8) ---

def _args(**kw):
    base = dict(
        type=["datarate"], duration=15, exclude=None, quiet=True, server_host="ssgberk-server",
        audit=False, new=False, clean=False, mode="benchmark", list_tests=False,
        number_of_files="10", content_size="0.5", min_runs="1", verbose=False, parse=None,
        results_environment="x", results_name="n", results_upload_uri=None, test=None,
        test_dir=None, test_lang=None, network_mode=None)
    base.update(kw)
    return types.SimpleNamespace(**base)


def test_catalog_dir_selects_the_catalog_root(monkeypatch, tmp_path):
    monkeypatch.setenv("FWROOT", str(tmp_path))
    default = BenchmarkConfig(_args())
    assert default.lang_root == str(tmp_path / "frameworks")
    chosen = tmp_path / "elsewhere"
    chosen.mkdir()
    cfg = BenchmarkConfig(_args(catalog_dir=str(chosen)))
    assert cfg.lang_root == str(chosen)
    assert cfg.catalog["name"] == "ssg" and cfg.catalog["lock"] == "unlocked"


def test_config_keeps_the_preflight_provenance(monkeypatch, tmp_path):
    monkeypatch.setenv("FWROOT", str(tmp_path))
    prov = {"name": "ssg", "commit": SHA_A, "contractVersion": 1, "lock": "locked",
            "lockedCommit": SHA_A, "dirty": False}
    assert BenchmarkConfig(_args(catalog_provenance=prov)).catalog == prov


def test_parser_has_the_catalog_options():
    import importlib.util
    spec = importlib.util.spec_from_file_location("run_tests_mod", ROOT / "toolset/run-tests.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    args = mod.build_parser().parse_args(["--catalog", "ssg", "--catalog-dir", "/catalog",
                                          "--no-index-check"])
    assert (args.catalog, args.catalog_dir, args.no_index_check) == ("ssg", "/catalog", True)
    default = mod.build_parser().parse_args([])
    assert (default.catalog, default.catalog_dir, default.no_index_check) == (None, None, False)


def test_run_refuses_an_unsupported_catalog_before_building(monkeypatch, tmp_path, capsys):
    import importlib.util
    spec = importlib.util.spec_from_file_location("run_tests_mod2", ROOT / "toolset/run-tests.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setenv("FWROOT", str(tmp_path))
    built = []
    monkeypatch.setattr(mod, "Benchmarker", lambda config: built.append(config))
    rc = mod.main(["x", "--catalog-dir", str(ROOT / "tests/fixtures/catalogs/algorithms"),
                   "--list-tests"])
    assert rc == 1 and built == []
    assert "cannot run" in capsys.readouterr().out


def test_results_json_has_the_catalog_object(fake_benchmarker):
    from toolset.utils.results import Results
    prov = {"name": "ssg", "commit": SHA_A, "contractVersion": 1, "lock": "locked",
            "lockedCommit": SHA_A, "dirty": False}
    fake_benchmarker.config.catalog = prov
    out = Results(fake_benchmarker)._Results__to_jsonable()
    assert out["catalog"] == prov and out["schemaVersion"] == 2


def test_reparse_keeps_the_stored_catalog_and_does_not_claim_the_current_one(fake_benchmarker):
    from toolset.utils.results import Results
    fake_benchmarker.config.catalog = {"name": "ssg", "commit": SHA_B, "contractVersion": 1,
                                       "lock": "locked", "lockedCommit": SHA_B, "dirty": False}
    stored = {"name": "ssg", "commit": SHA_A, "contractVersion": 1, "lock": "locked",
              "lockedCommit": SHA_A, "dirty": False}
    results = Results(fake_benchmarker)
    results._stored_run = {"catalog": stored}
    assert results._Results__to_jsonable()["catalog"] == stored
    results._stored_run = {}  # a run stored before spec 012
    assert results._Results__to_jsonable()["catalog"] is None


# --- merging results of one catalog (spec 012 R-9) ---

def _result(name, commit, lock="locked", dirty=False, **extra):
    base = {"schemaVersion": 2, "frameworks": [name], "rawData": {"datarate": {name: [{"mean": 1}]}},
            "succeeded": {"datarate": [name]}, "failed": {"datarate": []},
            "numberOfFiles": "10", "contentSize": "0.500", "startTime": 1, "completionTime": 2,
            "catalog": {"name": "ssg", "commit": commit, "contractVersion": 1, "lock": lock,
                        "lockedCommit": SHA_A, "dirty": dirty}}
    base.update(extra)
    return base


def test_merge_keeps_the_common_provenance():
    merged = merge_results.merge([_result("a", SHA_A), _result("b", SHA_A)])
    assert merged["catalog"]["commit"] == SHA_A and merged["catalog"]["lock"] == "locked"


def test_merge_refuses_conflicting_source_commits():
    with pytest.raises(cs.CatalogError, match="different source commits: a{40}, b{40}"):
        merge_results.merge([_result("a", SHA_A), _result("b", SHA_B)])


def test_merge_refuses_different_catalogs():
    other = _result("b", SHA_A)
    other["catalog"]["name"] = "algorithms"
    with pytest.raises(cs.CatalogError, match="different catalogs"):
        merge_results.merge([_result("a", SHA_A), other])


def test_merge_takes_the_weakest_lock_state_and_ignores_legacy_inputs():
    legacy = _result("c", SHA_A)
    del legacy["catalog"]
    merged = merge_results.merge([
        _result("a", SHA_A), _result("b", SHA_A, lock="dirty", dirty=True), legacy])
    assert merged["catalog"]["lock"] == "dirty" and merged["catalog"]["dirty"] is True
    assert "catalog" not in merge_results.merge([legacy])


def test_merge_cli_refuses_a_conflicting_round_and_writes_nothing(tmp_path, capsys):
    paths = []
    for n, sha in enumerate((SHA_A, SHA_B)):
        p = tmp_path / f"r{n}.json"
        p.write_text(json.dumps(_result(f"g{n}", sha)))
        paths.append(str(p))
    out = tmp_path / "out"
    assert merge_results.main(["--out", str(out), "--by-cell", *paths]) == 1
    assert "different source commits" in capsys.readouterr().out
    assert not out.exists()


# --- the CLI and the launcher ---

def test_catalog_lock_cli(tmp_path):
    def run(*args):
        return subprocess.run([sys.executable, str(ROOT / "tools/catalog_lock.py"), *args],
                              capture_output=True, text=True)
    ok = run("validate")
    assert ok.returncode == 0 and ok.stdout.startswith("ok: 3 catalogs")
    assert run("get", "ssg", "commit").stdout.strip() == "0012b37935310768134516f45f3c21c160f8a767"
    assert run("get", "algorithms", "runnable").stdout.strip() == "false"
    refused = run("materialize", "algorithms", "--dest", str(tmp_path / "x"))
    assert refused.returncode == 1 and "not runnable" in refused.stderr and not (tmp_path / "x").exists()
    assert run("get", "nope", "commit").returncode == 1

    repo = tmp_path / "repo"
    sha = _repo(repo)
    lock = tmp_path / "lock.json"
    lock.write_text(json.dumps(_locked(sha)))
    done = run("--lock", str(lock), "materialize", "ssg", "--dest", str(tmp_path / "ssg"),
               "--remote", str(repo))
    assert done.returncode == 0 and done.stdout.strip() == str(tmp_path / "ssg")
    assert run("--lock", str(lock), "verify", "ssg", str(tmp_path / "ssg")).returncode == 0
    (tmp_path / "ssg" / "README.md").write_text("edited\n")
    bad = run("--lock", str(lock), "verify", "ssg", str(tmp_path / "ssg"))
    assert bad.returncode == 1 and "uncommitted changes" in bad.stdout
    broken = tmp_path / "broken.json"
    broken.write_text("{")
    assert run("--lock", str(broken), "validate").returncode == 1


def test_launcher_mounts_the_selected_catalog_and_passes_it_to_the_toolset():
    text = (ROOT / "ssgberk").read_text()
    assert "--catalog-dir)" in text and "--catalog)" in text
    assert '-v "${CATALOG_DIR}:/catalog:${CATALOG_MODE}"' in text and "CATALOG_MODE=ro" in text
    assert "--catalog-dir /catalog" in text
    assert "tools/catalog_lock.py" in text and "materialize" in text
    assert subprocess.run(["bash", "-n", str(ROOT / "ssgberk")]).returncode == 0


def _run_launcher(tmp_path, *args):
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    docker = fake / "docker"
    docker.write_text('#!/bin/bash\ncase "$1" in network|build) cat >/dev/null </dev/null; exit 0;;\n'
                      'run) shift; for a in "$@"; do printf "%s\\n" "$a"; done;; esac\n')
    docker.chmod(0o755)
    env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}")
    return subprocess.run(["/bin/bash", str(ROOT / "ssgberk"), *args], capture_output=True,
                          text=True, env=env, cwd=tmp_path)


def test_launcher_mounts_an_explicit_catalog_dir_read_only(tmp_path):
    catalog = tmp_path / "my catalog"
    catalog.mkdir()
    run = _run_launcher(tmp_path, "--catalog-dir", str(catalog), "--test", "hugo")
    assert run.returncode == 0, run.stderr
    argv = run.stdout.splitlines()
    assert f"{catalog}:/catalog:ro" in argv
    assert argv[-4:] == ["--test", "hugo", "--catalog-dir", "/catalog"]
    assert str(catalog) not in argv[-4:]


def test_launcher_new_needs_a_writable_catalog_and_help_needs_none(tmp_path):
    catalog = tmp_path / "c"
    catalog.mkdir()
    new = _run_launcher(tmp_path, "--catalog-dir", str(catalog), "--new")
    assert f"{catalog}:/catalog:rw" in new.stdout.splitlines()
    helped = _run_launcher(tmp_path, "--help")
    assert helped.returncode == 0 and "/catalog" not in helped.stdout


@pytest.mark.parametrize("args", [["--catalog-dir"], ["--catalog-dir", "--test", "hugo"],
                                  ["--catalog-dir="], ["--catalog"]])
def test_launcher_rejects_a_missing_catalog_value(tmp_path, args):
    run = _run_launcher(tmp_path, *args)
    assert run.returncode == 1 and "needs" in run.stderr and "run" not in run.stdout.split()


def test_launcher_refuses_a_locked_catalog_that_is_not_runnable(tmp_path):
    run = _run_launcher(tmp_path, "--catalog", "algorithms", "--test", "x")
    assert run.returncode == 1 and "not runnable" in run.stderr
