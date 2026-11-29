# Tasks: 011 HTTP Test Type

Spec: [spec.md](spec.md). Plan: [plan.md](plan.md). Issue: #58. One commit per task.

- [x] 1 Registry and checker rule (R-1, R-2). `tests/test_registry.py`; existing `test_check_catalog.py` unchanged.
- [x] 2 `tools/docker_util.py` with `kill_container`; `run_algorithm.py` imports it (R-7). `test_run_algorithm.py` unchanged and green.
- [x] 3 `http_type.py`: endpoint table, rules, markers; `tests/fixtures/http_vectors.json` (R-4, R-5, R-6, R-9). `tests/test_http_type.py`.
- [x] 4 Schema: `http` needs a URL key (R-8). `tests/test_schemas.py` cases.
- [x] 5 `tools/run_http.py` (R-3, R-6). `tests/test_run_http.py` with mocked Docker and a stub server.
- [x] 6 Fixture catalog `tests/fixtures/catalogs/web-frameworks/` and Docker E2E; CI job `catalog-http-e2e` (acceptance 4).
- [x] 7 Docs: spec 010 (R-12 row, Out of scope), spec 010 plan status, `docs/specs/ROADMAP.md`, README section.
- [x] 8 Final check: `ruff check toolset tests tools`, `pytest -q`, `compileall`, E2E, acceptance 5 diff.
- [x] 9 Container isolation (R-11), specified and implemented in spec 013 (issue #62).
- [x] 10 Dockerfile confinement (R-12, acceptance 5a), issue #63: `resolve_dockerfile` in `tools/run_http.py`, tests in `tests/test_run_http.py`.
