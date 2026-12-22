import pathlib
import sys

import pytest

from toolset.utils import test_type_registry as registry

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import check_catalog  # noqa: E402


def test_execution_models():
    assert registry.get("datarate").execution == "runner"
    assert registry.get("algorithm").execution == "runner"
    assert registry.get("http").execution == "server"
    assert set(registry.TEST_TYPES) == {"datarate", "algorithm", "http"}


def test_unknown_type_is_a_key_error():
    with pytest.raises(KeyError):
        registry.get("grpc")


@pytest.mark.parametrize("names,expected", [
    (["datarate"], True), (["algorithm"], True), (["http"], False),
    (["http", "algorithm"], True), ([], False),
])
def test_needs_runner(names, expected):
    assert registry.needs_runner(names) is expected


def test_registry_imports_only_the_stdlib():
    import ast
    tree = ast.parse((ROOT / "toolset" / "utils" / "test_type_registry.py").read_text())
    modules = [n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    modules += [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    assert modules == ["collections"]


def _manifest(tmp_path, test_types, with_runner):
    import json
    catalog = tmp_path / "c"
    (catalog / "schema").mkdir(parents=True)
    (catalog / "schema" / "m.json").write_text("{}")
    doc = {"contractVersion": 1, "name": "web-frameworks", "testTypes": test_types,
           "implementations": "*/*", "metadata": {"file": "meta.json", "schema": "schema/m.json"},
           "index": {"file": "index.json", "key": "items", "check": "true"}}
    if with_runner:
        doc["runner"] = {"file": "run.sh", "canonical": "run.sh"}
        (catalog / "run.sh").write_text("#!/bin/sh\n")
    (catalog / "catalog.json").write_text(json.dumps(doc))
    return catalog


@pytest.mark.parametrize("test_types,with_runner,flagged", [
    (["http"], False, False),
    (["algorithm"], False, True),
    (["datarate"], False, True),
    (["http", "algorithm"], False, True),
    (["http"], True, False),
])
def test_checker_runner_rule_follows_the_registry(tmp_path, test_types, with_runner, flagged):
    catalog = _manifest(tmp_path, test_types, with_runner)
    lines = check_catalog.check(str(catalog), skip_index=True)
    got = any("runner is required unless the catalog is http-only" in x for x in lines)
    assert got is flagged
