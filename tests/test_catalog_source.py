import copy
import json
import os
import pathlib
import re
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
    (lambda d: d["catalogs"][0].update(commit=SHA_A + "\n"), "commit"),
    (lambda d: d["catalogs"][0].update(commit="\n" + SHA_A), "commit"),
    (lambda d: d["catalogs"][0].update(repository="https://github.com/BenchCommons/catalog-ssg\n"), "repository"),
    (lambda d: d["catalogs"][0].update(repository="https://github.com/BenchCommons/."), "repository"),
    (lambda d: d["catalogs"][0].update(repository="https://github.com/BenchCommons/.."), "repository"),
    (lambda d: d["catalogs"][0].update(repository="https://github.com/BenchCommons/.git"), "repository"),
    (lambda d: d["catalogs"][0].update(repository="https://github.com/BenchCommons/catalog-ssg.git"), "repository"),
    (lambda d: d["catalogs"][0].update(repository="https://github.com/BenchCommons/catalog-ssg/"), "repository"),
    (lambda d: d["catalogs"][0].update(repository="https://github.com/BenchCommons/catalog-ssg/x"), "repository"),
    (lambda d: d["catalogs"][0].update(repository="https://github.com/BenchCommons/"), "repository"),
    (lambda d: d["catalogs"][0].update(repository="https://github.com/BenchCommons/a b"), "repository"),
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


def test_lock_validation_is_complete_string_even_where_the_schema_pattern_is_not():
    # Python's `$` matches before a trailing newline, so validate_lock checks with fullmatch too
    doc = _lock(commit=SHA_A + "\n")
    assert any("40 lowercase hex characters, nothing else" in p for p in cs.validate_lock(doc))
    doc = _lock(repository="https://github.com/BenchCommons/catalog-ssg.git")
    assert any("plain name" in p for p in cs.validate_lock(doc))
    for bad in (".", "..", ".git"):  # the schema pattern already refuses a name that starts with a dot
        problems = cs.validate_lock(_lock(repository="https://github.com/BenchCommons/" + bad))
        assert any("repository" in p for p in problems), bad
    assert cs.validate_lock(_lock(repository="https://github.com/BenchCommons/catalog-ssg")) == []
    assert cs.validate_lock(_lock(repository="https://github.com/BenchCommons/a.b_c-d")) == []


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
    tmp_path = pathlib.Path(tmp_path)
    root = tmp_path / "ssg"
    shutil_tree = ROOT / "tests/fixtures/catalogs/ssg-mini"
    import shutil
    shutil.copytree(shutil_tree, root)
    manifest = json.loads((root / "catalog.json").read_text())
    manifest["index"]["check"] = check
    (root / "catalog.json").write_text(json.dumps(manifest))
    return str(root)


def test_the_toolset_never_executes_the_catalog_index_check(tmp_path):
    marker = tmp_path / "executed"
    root = _ssg_with_index(tmp_path, f"touch {marker}; exit 3")
    # the toolset container has the Docker socket: preflight only looks at files
    assert cs.preflight(root, "ssg")["name"] == "ssg"
    assert cs.check_index(root, cs.load_manifest(root, "ssg")[0]) is None
    assert not marker.exists()


def test_a_missing_index_file_is_stale_without_running_anything(tmp_path):
    marker = tmp_path / "executed"
    root = _ssg_with_index(tmp_path, f"touch {marker}")
    os.remove(os.path.join(root, "generators.json"))
    with pytest.raises(cs.CatalogError, match="stale index: generators.json not found"):
        cs.preflight(root, "ssg")
    assert cs.preflight(root, "ssg", skip_index=True)["name"] == "ssg"
    assert not marker.exists()


def test_index_check_tool_runs_the_command_and_reports_a_stale_index(tmp_path, capsys):
    from tools import index_check
    stale = _ssg_with_index(tmp_path / "a", "echo index is older than the sources >&2; exit 3")
    assert index_check.main([stale, "--catalog", "ssg"]) == 1
    assert "stale index: `echo index" in capsys.readouterr().out
    current = _ssg_with_index(tmp_path / "b", "true")
    assert index_check.main([current]) == 0
    ran = tmp_path / "ran"
    runs = _ssg_with_index(tmp_path / "c", f"touch {ran}")
    assert index_check.main([runs]) == 0 and ran.exists()
    assert index_check.main([str(tmp_path / "nope")]) == 1
    assert "does not exist" in capsys.readouterr().out
    algorithms = str(ROOT / "tests/fixtures/catalogs/algorithms")
    assert index_check.main([algorithms]) == 1
    assert "cannot run" in capsys.readouterr().out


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


# --- reading a catalog checkout never runs a program named by its own git config ---

def _booby_trapped_repo(tmp_path, key, value, attributes=None):
    repo = tmp_path / "evil"
    sha = _repo(repo, {"README.md": "x\n", ".gitattributes": attributes or ""})
    _git(repo, "config", "--local", key, value)
    (repo / "README.md").write_text("changed so that status has work to do\n")
    return repo, sha


@pytest.mark.parametrize("key,attributes", [
    ("core.fsmonitor", None),
    ("filter.trap.clean", "README.md filter=trap\n"),
    ("diff.external", None),
    ("core.hooksPath", None),
    ("core.pager", None),
    ("include.path", None),
])
def test_a_catalog_git_config_cannot_run_a_program_in_the_toolset(tmp_path, key, attributes):
    marker = tmp_path / "pwned"
    command = f"touch {marker}; cat" if key.startswith("filter") else f"touch {marker}"
    repo, sha = _booby_trapped_repo(tmp_path, key, command, attributes)
    commit, dirty = cs.checkout_state(str(repo))
    assert (commit, dirty) == (sha, None)  # HEAD is readable, the tree is not inspected
    lock = tmp_path / "lock.json"
    lock.write_text(json.dumps(_locked(sha)))
    got = cs.describe(str(repo), "ssg", str(lock))
    assert got["commit"] == sha and got["lock"] == "unlocked" and got["dirty"] is None
    assert cs.verify(_locked(sha), "ssg", str(repo))
    with pytest.raises(cs.CatalogError, match="cannot tell whether the tree is clean"):
        cs.materialize(_locked(sha), "ssg", str(repo), remote=str(repo))
    assert not marker.exists()


def test_the_git_hardening_overrides_a_program_even_when_config_is_plain(tmp_path):
    marker = tmp_path / "pwned"
    repo = tmp_path / "r"
    sha = _repo(repo)
    # a program named by core.fsmonitor, forced through the environment instead of the repo file
    env_key = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.fsmonitor",
               "GIT_CONFIG_VALUE_0": f"touch {marker}"}
    for k, v in env_key.items():
        os.environ[k] = v
    try:
        assert cs.checkout_state(str(repo)) == (sha, False)
    finally:
        for k in env_key:
            del os.environ[k]
    assert not marker.exists()


def test_ordinary_clone_config_is_plain(tmp_path):
    remote = tmp_path / "remote"
    _repo(remote)
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(remote), str(clone))
    _git(clone, "config", "user.name", "someone")
    _git(clone, "config", "commit.gpgsign", "true")
    assert cs.checkout_state(str(clone))[1] is False


def test_materialize_does_not_fetch_into_an_unborn_repo_with_a_program_in_its_config(tmp_path):
    marker = tmp_path / "pwned"
    src = tmp_path / "src"
    sha = _repo(src, {"README.md": "x\n", ".gitattributes": "* filter=trap\n"})
    dest = tmp_path / "dest"
    dest.mkdir()
    _git(dest, "init", "-q")
    _git(dest, "config", "filter.trap.smudge", f"touch {marker}; cat")
    _git(dest, "config", "filter.trap.required", "false")
    with pytest.raises(cs.CatalogError, match="git config is not plain"):
        cs.materialize(_locked(sha), "ssg", str(dest), remote=str(src))
    assert not marker.exists() and os.listdir(dest) == [".git"]


@pytest.mark.parametrize("flag", ["--skip-worktree", "--assume-unchanged"])
def test_a_file_hidden_from_status_still_makes_the_tree_dirty(tmp_path, flag):
    repo = tmp_path / "r"
    sha = _repo(repo)
    (repo / "README.md").write_text("modified and hidden\n")
    _git(repo, "update-index", flag, "README.md")
    assert _git(repo, "status", "--porcelain") == ""  # git itself reports nothing
    assert cs.checkout_state(str(repo)) == (sha, True)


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


def test_merge_takes_the_weakest_lock_state():
    merged = merge_results.merge([
        _result("a", SHA_A), _result("b", SHA_A, lock="dirty", dirty=True), _result("c", SHA_A)])
    assert merged["catalog"]["lock"] == "dirty" and merged["catalog"]["dirty"] is True


def test_merge_of_legacy_results_is_unchanged():
    legacy = [_result("a", SHA_A), _result("b", SHA_A)]
    for r in legacy:
        del r["catalog"]
    assert "catalog" not in merge_results.merge(legacy)


def test_merge_refuses_a_mix_of_legacy_and_provenance_results():
    legacy = _result("c", SHA_A)
    del legacy["catalog"]
    with pytest.raises(cs.CatalogError, match="with and without catalog provenance"):
        merge_results.merge([_result("a", SHA_A), legacy])
    null_catalog = _result("d", SHA_A)
    null_catalog["catalog"] = None  # a --parse of a run stored before spec 012
    with pytest.raises(cs.CatalogError, match="with and without catalog provenance"):
        merge_results.merge([_result("a", SHA_A), null_catalog])


@pytest.mark.parametrize("bad", [None, "", "abc", "A" * 40, SHA_A + "\n", 7])
def test_merge_fails_closed_on_an_unknown_source_commit(bad):
    # two results from distinct catalogs that both lack a commit must not look identical
    one, two = _result("a", bad), _result("b", bad)
    with pytest.raises(cs.CatalogError, match="source commit is unknown"):
        merge_results.merge([one, two])
    with pytest.raises(cs.CatalogError, match="source commit is unknown"):
        merge_results.merge([_result("a", SHA_A), one])
    with pytest.raises(cs.CatalogError, match="source commit is unknown"):
        merge_results.merge([one])


def _with(result, **catalog):
    result["catalog"].update(catalog)
    return result


def test_merge_dirty_is_unknown_when_any_input_tree_was_not_inspected():
    unknown = _result("a", SHA_A, lock="unlocked", dirty=None)
    clean = _result("b", SHA_A)
    assert merge_results.merge([unknown, clean])["catalog"]["dirty"] is None
    # an unknown tree is not hidden by a dirty one: the merge does not claim to know
    dirty = _result("c", SHA_A, lock="dirty", dirty=True)
    assert merge_results.merge([unknown, dirty])["catalog"]["dirty"] is None
    assert merge_results.merge([unknown, clean])["catalog"]["lock"] == "unlocked"
    for odd in ("yes", 1, [], {}):
        bad = _with(_result("d", SHA_A, lock="unlocked"), dirty=odd)
        assert merge_results.merge([bad, clean])["catalog"]["dirty"] is None


def test_merge_dirty_is_known_only_when_every_input_knows_it():
    assert merge_results.merge([_result("a", SHA_A), _result("b", SHA_A)])["catalog"]["dirty"] is False
    one_dirty = _result("c", SHA_A, lock="dirty", dirty=True)
    assert merge_results.merge([_result("a", SHA_A), one_dirty])["catalog"]["dirty"] is True


@pytest.mark.parametrize("claim,overrides", [
    ("locked", {"dirty": True}),
    ("locked", {"dirty": None}),
    ("locked", {"dirty": "no"}),
    ("locked", {"dirty": 0}),
    ("locked", {"lockedCommit": SHA_B}),
    ("locked", {"lockedCommit": None}),
    ("dirty", {"dirty": False}),
    ("dirty", {"dirty": None}),
    ("dirty", {"lockedCommit": SHA_B}),
    ("dirty", {"lockedCommit": None}),
])
def test_merge_refuses_a_lock_claim_its_own_fields_contradict(claim, overrides):
    liar = _with(_result("a", SHA_A, lock=claim, dirty=(claim == "dirty")), **overrides)
    with pytest.raises(cs.CatalogError, match=f"lock={claim} contradicts"):
        merge_results.merge([liar])
    # next to an honest result it is refused too (a moved lockedCommit is caught first)
    with pytest.raises(cs.CatalogError, match=f"lock={claim} contradicts|different locks"):
        merge_results.merge([liar, _result("b", SHA_A)])


def test_merge_accepts_the_states_describe_can_produce():
    consistent = [
        _result("a", SHA_A, lock="locked", dirty=False),
        _result("b", SHA_A, lock="dirty", dirty=True),
        _with(_result("c", SHA_A, lock="unlocked", dirty=None), lockedCommit=SHA_A),
        _with(_result("d", SHA_A, lock="unlocked", dirty=False), lockedCommit=SHA_A),
    ]
    assert merge_results.merge(consistent)["catalog"]["lock"] == "unlocked"
    assert merge_results.merge(consistent[:2])["catalog"]["lock"] == "dirty"
    # unlocked is the weakest claim: a different commit than the lock is a valid unlocked run
    elsewhere = _with(_result("e", SHA_B, lock="unlocked", dirty=False), lockedCommit=SHA_A)
    assert merge_results.merge([elsewhere])["catalog"]["lock"] == "unlocked"


def test_merge_cli_refuses_a_contradictory_lock_claim_and_writes_nothing(tmp_path, capsys):
    p = tmp_path / "r.json"
    p.write_text(json.dumps(_with(_result("g", SHA_A), dirty=True)))  # lock=locked, dirty=true
    out = tmp_path / "out"
    assert merge_results.main(["--out", str(out), str(p)]) == 1
    assert "lock=locked contradicts" in capsys.readouterr().out and not out.exists()


def test_describe_never_produces_a_contradictory_claim(tmp_path):
    repo = tmp_path / "ssg"
    sha = _repo(repo)
    lock = tmp_path / "lock.json"
    for pin in (sha, SHA_B):
        lock.write_text(json.dumps(_locked(pin)))
        for dirty in (False, True):
            (repo / "README.md").write_text("x\n" if not dirty else "edited\n")
            claim = cs.describe(str(repo), "ssg", str(lock))
            assert cs.merge_provenance([claim])["lock"] == claim["lock"]


def test_merge_refuses_different_contract_versions():
    other = _with(_result("b", SHA_A), contractVersion=2)
    with pytest.raises(cs.CatalogError, match="different contract versions: 1, 2"):
        merge_results.merge([_result("a", SHA_A), other])


@pytest.mark.parametrize("bad", [None, "1", True, 1.0, [1]])
def test_merge_refuses_a_missing_or_non_integer_contract_version(bad):
    broken = _with(_result("b", SHA_A), contractVersion=bad)
    with pytest.raises(cs.CatalogError, match="contractVersion is missing or not an integer"):
        merge_results.merge([_result("a", SHA_A), broken])
    del broken["catalog"]["contractVersion"]
    with pytest.raises(cs.CatalogError, match="contractVersion is missing or not an integer"):
        merge_results.merge([broken])


def test_merge_refuses_results_judged_against_different_locks():
    moved = _with(_result("b", SHA_A), lockedCommit=SHA_B)
    with pytest.raises(cs.CatalogError, match="different locks"):
        merge_results.merge([_result("a", SHA_A), moved])
    # the lock moved from "none" to a commit: also a difference
    unlocked = _with(_result("c", SHA_A, lock="unlocked"), lockedCommit=None)
    with pytest.raises(cs.CatalogError, match="different locks: None"):
        merge_results.merge([_result("a", SHA_A), unlocked])


@pytest.mark.parametrize("bad", ["abc", "A" * 40, SHA_A + "\n", 5, True])
def test_merge_refuses_a_malformed_locked_commit(bad):
    broken = _with(_result("b", SHA_A), lockedCommit=bad)
    with pytest.raises(cs.CatalogError, match="lockedCommit is malformed"):
        merge_results.merge([broken])


def test_merge_keeps_the_agreed_contract_version_and_locked_commit():
    merged = merge_results.merge([_result("a", SHA_A), _result("b", SHA_A)])["catalog"]
    assert merged["contractVersion"] == 1 and merged["lockedCommit"] == SHA_A


def test_merge_cli_refuses_a_contract_version_conflict_and_writes_nothing(tmp_path, capsys):
    paths = []
    for n, version in enumerate((1, 2)):
        p = tmp_path / f"r{n}.json"
        p.write_text(json.dumps(_with(_result(f"g{n}", SHA_A), contractVersion=version)))
        paths.append(str(p))
    out = tmp_path / "out"
    assert merge_results.main(["--out", str(out), "--by-cell", *paths]) == 1
    assert "different contract versions" in capsys.readouterr().out and not out.exists()


def test_merge_rejects_a_non_string_catalog_name_without_crashing():
    bad = _result("a", SHA_A)
    bad["catalog"]["name"] = ["x"]
    with pytest.raises(cs.CatalogError, match="is not a string"):
        merge_results.merge([bad, _result("b", SHA_A)])


def test_merge_writes_an_unknown_lock_value_as_unlocked():
    weird = _result("a", SHA_A, lock="weird")
    merged = merge_results.merge([weird, _result("b", SHA_A)])
    assert merged["catalog"]["lock"] == "unlocked"


def test_merge_cli_refuses_unknown_commits_and_writes_nothing(tmp_path, capsys):
    paths = []
    for n in range(2):
        p = tmp_path / f"r{n}.json"
        p.write_text(json.dumps(_result(f"g{n}", None)))
        paths.append(str(p))
    out = tmp_path / "out"
    assert merge_results.main(["--out", str(out), *paths]) == 1
    assert "source commit is unknown" in capsys.readouterr().out
    assert not out.exists()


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


def _run_launcher(tmp_path, *args, fail_check=False):
    """Run ssgberk with a fake docker; returns (completed, [argv of each `docker run`])."""
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    log = tmp_path / "docker-runs.json"
    log.write_text("")
    docker = fake / "docker"
    docker.write_text(
        '#!/bin/bash\n'
        'case "$1" in\n'
        '  network|build) cat >/dev/null </dev/null; exit 0;;\n'
        '  run) shift; printf "%s\\0" "$@" | python3 -c "import sys,json;'
        'a=sys.stdin.buffer.read().split(b\'\\0\')[:-1];'
        'open(sys.argv[1],\'a\').write(json.dumps([x.decode() for x in a])+\'\\n\')" "' + str(log) + '"\n'
        '     case "$*" in *index_check.py*) [ -z "$FAKE_CHECK_FAILS" ] || { echo stale index: x; exit 1; };; esac;;\n'
        'esac\n')
    docker.chmod(0o755)
    env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}")
    if fail_check:
        env["FAKE_CHECK_FAILS"] = "1"
    done = subprocess.run(["/bin/bash", str(ROOT / "ssgberk"), *args], capture_output=True,
                          text=True, env=env, cwd=tmp_path)
    runs = [json.loads(line) for line in log.read_text().splitlines()]
    return done, runs


def test_launcher_mounts_an_explicit_catalog_dir_read_only(tmp_path):
    catalog = tmp_path / "my catalog"
    catalog.mkdir()
    run, calls = _run_launcher(tmp_path, "--catalog-dir", str(catalog), "--test", "hugo")
    assert run.returncode == 0, run.stderr
    main = calls[-1]
    assert f"{catalog}:/catalog:ro" in main
    assert main[-4:] == ["--test", "hugo", "--catalog-dir", "/catalog"]
    assert str(catalog) not in main[-4:]


def test_launcher_accepts_the_equals_form_with_spaces_in_both_paths(tmp_path):
    catalog = tmp_path / "my catalog"
    catalog.mkdir()
    run, calls = _run_launcher(tmp_path, f"--catalog-dir={catalog}", "--catalog=ssg", "--test", "hugo")
    assert run.returncode == 0, run.stderr
    assert [f"{catalog}:/catalog:ro" in c for c in calls] == [True, True]
    assert calls[0][-3:] == ["/catalog", "--catalog", "ssg"]
    assert calls[-1][-2:] == ["--catalog-dir", "/catalog"] and "--catalog=ssg" in calls[-1]


def test_launcher_new_needs_a_writable_catalog_and_help_needs_none(tmp_path):
    catalog = tmp_path / "c"
    catalog.mkdir()
    _, calls = _run_launcher(tmp_path, "--catalog-dir", str(catalog), "--new")
    assert f"{catalog}:/catalog:rw" in calls[-1]
    helped, calls = _run_launcher(tmp_path, "--help")
    assert helped.returncode == 0 and len(calls) == 1 and "/catalog" not in " ".join(calls[0])


@pytest.mark.parametrize("args", [["--catalog-dir"], ["--catalog-dir", "--test", "hugo"],
                                  ["--catalog-dir="], ["--catalog"]])
def test_launcher_rejects_a_missing_catalog_value(tmp_path, args):
    run, calls = _run_launcher(tmp_path, *args)
    assert run.returncode == 1 and "needs" in run.stderr and calls == []


def test_launcher_refuses_a_locked_catalog_that_is_not_runnable(tmp_path):
    run, calls = _run_launcher(tmp_path, "--catalog", "algorithms", "--test", "x")
    assert run.returncode == 1 and "not runnable" in run.stderr and calls == []


# --- isolation of catalog code (spec 012 R-6) ---

def _check_and_main(tmp_path, *extra):
    catalog = tmp_path / "cat"
    catalog.mkdir(exist_ok=True)
    done, calls = _run_launcher(tmp_path, "--catalog-dir", str(catalog), "--test", "hugo", *extra)
    return done, calls, catalog


def test_the_index_check_runs_in_an_isolated_container_before_the_toolset(tmp_path):
    done, calls, catalog = _check_and_main(tmp_path)
    assert done.returncode == 0, done.stderr
    assert len(calls) == 2
    check, main = calls
    joined = " ".join(check)
    assert "index_check.py" in joined and check[check.index("--entrypoint") + 1] == "python3"
    assert check[check.index("--network") + 1] == "none"
    assert check[check.index("--cap-drop") + 1] == "ALL"
    assert "no-new-privileges" in check[check.index("--security-opt") + 1]
    assert "--read-only" in check and "--pids-limit" in check and "--memory" in check
    assert check[check.index("--tmpfs") + 1] == "/tmp"
    assert re.fullmatch(r"\d+:\d+", check[check.index("--user") + 1])
    envs = [check[i + 1] for i, a in enumerate(check) if a == "-e"]
    assert envs == ["HOME=/tmp"]
    assert "docker.sock" not in joined and not any(a == "-e" and "TOKEN" in b
                                                   for a, b in zip(check, check[1:]))
    # the catalog and every tool path are mounted read-only, and the whole tool checkout is not
    mounts = [check[i + 1] for i, a in enumerate(check) if a == "-v"]
    assert all(m.endswith(":ro") for m in mounts), mounts
    assert f"{catalog}:/catalog:ro" in mounts
    assert not any(m.endswith(":/FrameworkBenchmarks:ro") or m.endswith(":/FrameworkBenchmarks")
                   for m in mounts)
    assert not any("/.git" in m for m in mounts)
    # the toolset itself never runs the check, and only it gets the socket
    assert "index_check.py" not in " ".join(main)
    assert any("docker.sock" in a for a in main)


def test_a_failed_isolated_check_stops_the_run_before_the_toolset(tmp_path):
    catalog = tmp_path / "cat"
    catalog.mkdir()
    done, calls = _run_launcher(tmp_path, "--catalog-dir", str(catalog), "--test", "hugo",
                                fail_check=True)
    assert done.returncode == 1 and "index check failed" in done.stderr
    assert len(calls) == 1 and "index_check.py" in " ".join(calls[0])


def test_no_index_check_skips_the_isolated_container_and_reaches_the_toolset(tmp_path):
    done, calls, _ = _check_and_main(tmp_path, "--no-index-check")
    assert done.returncode == 0 and len(calls) == 1 and "--no-index-check" in calls[0]


def test_catalog_id_is_passed_to_the_isolated_check(tmp_path):
    catalog = tmp_path / "cat"
    catalog.mkdir()
    _, calls = _run_launcher(tmp_path, "--catalog", "ssg", "--catalog-dir", str(catalog))
    check = calls[0]
    assert check[-3:] == ["/catalog", "--catalog", "ssg"]
