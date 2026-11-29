# 011 HTTP Test Type and Test Type Registry

- **Date:** 2026-11-28
- **Status:** implemented for verification (stage A); no load, no timing. Delivery is in `tasks.md`.
- **Repo:** `BenchCommons/tools-benchmark` (BT). It owns the test types of the catalog contract ([spec 010](../010-catalog-contract/spec.md) R-12).
- **Issue:** [#58](https://github.com/BenchCommons/tools-benchmark/issues/58). Parent: #29.
- **Consumers:** `BenchCommons/catalog-web-frameworks` (CW). Not consumers yet: `catalog-algorithms`, `catalog-ssg` (their rules do not change).
- **Related:** BT #30 and `perfratio#240` (engine and its output schema), `tools-dataset#1` (database input for stage B), CW spec 001 R3, R4, R5 (stages, mapping, verifier), `.product` ADR 0004.

## Context

Spec 010 declares three test types and says the `http` implementation is "a separate spec after CW 001" (spec 010, Out of scope). This is that spec. The facts below were audited, not assumed.

| Area | State on BT master `a5b4f3e` | State on CW `f1ee2e3` |
|---|---|---|
| `http` in schemas | name in `catalog.schema.json` and `benchmark_config.schema.json`; `then` requires only `port` | no `catalog.json`; `benchmark_config.json` keeps TechEmpower keys and has no `test_type` |
| Executable code | none. `check_catalog.py`: "Not checked yet: the `http` test type" | `tools/catalog.py` (`check`, `list`, `changed`, `lint-docker`, `verify`) and `tools/verify` (json and plaintext rules). 60 tests pass. Stages B and C: declared, not verified |
| `algorithm` | `algorithm_type.py`, `tools/run_algorithm.py`, E2E on a fixture catalog | not applicable |
| Runner rule in the checker | hard-coded: runner required unless the catalog is `http`-only | not applicable |
| Docs | spec 010 plan: "`http` is declared (parameters and config keys only) and refused at run time" | CW spec 001 tasks.md is not updated (CW#14) |

Two execution models exist and are mixed in the code:

| Model | Test types | Who runs inside the container | Who verifies | Who writes the markers |
|---|---|---|---|---|
| runner | `datarate`, `algorithm` | the canonical runner (R-5) | the runner, before `STARTTIME` | the runner |
| server | `http` | the image's `CMD` serving HTTP on `port` (R-6) | BT, from outside | BT |

## Goal

Make the model a property of the test type, not of the code paths, so `http` rules and `algorithm` rules are written, tested and changed separately. Deliver the part of `http` that needs no measurement engine: lifecycle and correctness verification.

## Requirements

- **R-1 Registry.** `toolset/utils/test_type_registry.py` lists every test type with: `name`, `execution` (`runner` or `server`), `parameters`, `config_keys`. It lists `datarate`, `algorithm` and `http` and nothing else. It has no import of any test type module, so a type can be changed without touching the registry.
- **R-2 Checker uses the registry.** `tools/check_catalog.py` requires `runner` when at least one of the manifest's `testTypes` has `execution: runner`. Every diagnostic for existing catalogs stays as it is today (ssg, algorithms, http-only without runner).
- **R-3 Server lifecycle.** For `http`, in this order: build the image (timeout); start a named container with `port` published on a free host port; wait until the server answers an HTTP request on the endpoint route (timeout); a TCP connect alone is not enough, because Docker's port proxy accepts connections on the published port before the server in the container listens; verify the endpoint (untimed); stop and remove the container, also on failure and timeout. The runner model is unchanged. **Isolation (R-11):** the container is the catalog's code and runs under the policy of [spec 013](../013-http-container-isolation/spec.md).
- **R-4 Endpoint table.** One cell is `(endpoint)`; `concurrency` and `durationSeconds` (spec 010 R-12) are declared and unused until the engine exists.

  | Endpoint | Config key | Stage | Here |
  |---|---|---|---|
  | `json` | `json_url` | A | verified |
  | `plaintext` | `plaintext_url` | A | verified |
  | `db` | `db_url` | B | declared, not verified |
  | `query` | `query_url` | B | declared, not verified |
  | `fortune` | `fortune_url` | B | declared, not verified |
  | `update` | `update_url` | B | declared, not verified |
  | `cached-query` | `cached_query_url` | C | declared, not verified |

  A cell for a stage B or C endpoint is `unsupported` with a reason naming the stage (spec 010 R-14). An endpoint whose config key is absent is `unsupported` too.
- **R-5 Stage A rules.** Same behaviour as CW spec 001 R5 for json and plaintext:
  - common: status 200; `Server`, `Date`, `Content-Type` present; `Content-Length` or `Transfer-Encoding` present; non-empty body; route at least 5 characters for json and 10 for plaintext; `Date` is an RFC 7231 IMF-fixdate (warning) and differs between two requests made `date_delay` seconds apart (failure);
  - json: `Content-Type` is `application/json` with optional `charset=utf-8`; body is a JSON object of string values with key `message` (case-insensitive) equal to `Hello, World!` (case-insensitive); other keys warn;
  - plaintext: `Content-Type` is `text/plain` with optional `charset=utf-8`; body contains `Hello, World!` (case-insensitive); extra bytes warn.

  A transport error is a failure. Warnings never fail a cell.
- **R-6 Markers and outcome.** BT writes the markers (spec 010 R-15): `BENCH_VERIFY_OK endpoint=<e> url=<u>` or `BENCH_VERIFY_FAIL endpoint=<e> <first failure>` or `BENCH_UNSUPPORTED endpoint=<e> <reason>`. No `STARTTIME` and no result block are written because nothing is timed. The driver's outcome is `verified`, `failed` or `unsupported`; `verified` is not a measurement and no timing key exists in it.
- **R-7 Separation.** `http_type.py` and `algorithm_type.py` do not import each other. Shared process helpers (kill a named container, pick a free port) live in `tools/docker_util.py`. `algorithm` behaviour does not change: `tests/test_algorithm_type.py` and `tests/test_run_algorithm.py` pass unchanged.
- **R-8 Config.** An entry with `test_type: http` needs `port` and at least one of the `*_url` keys of R-4. No catalog declares `test_type: http` today, so no config that is valid now becomes invalid. Entries without `test_type` (the TechEmpower shape) are not read by the schema; resolving them from `catalog.json` `testTypes` is left to the CW adoption spec.
- **R-9 Shared vectors.** `tests/fixtures/http_vectors.json` holds request/response cases with the expected verdict for R-5. BT tests use it. CW can run the same file against `tools/verify`; that is CW's decision.
- **R-11 Container isolation.** The `http` service container has no network egress (an internal network; the host verifier reaches it through a forwarder container that publishes the port on 127.0.0.1), no capabilities, `no-new-privileges`, a read-only root with bounded tmpfs mounts, and memory, CPU and pid limits. The options, the justified exceptions, the lifecycle and the tests are specified in [spec 013](../013-http-container-isolation/spec.md) (issue #62). The result contract of R-6 and R-10 is unchanged.
- **R-12 Dockerfile confinement.** The Dockerfile name comes from the catalog: the variant's `dockerfile` override (a non-empty string), or `<framework>.dockerfile` / `<framework>-<variant>.dockerfile` built from the `framework` field. Because `docker build -f` accepts a file outside the build context, the name must be a relative path inside the resolved implementation directory: not absolute (nor `~`, nor a drive such as `C:x`), no `..` segment, no NUL or backslash, no trailing `/`, and its real path after symlinks must be a file strictly inside the real implementation directory (a path comparison that cannot be made, such as different drives on Windows, counts as outside). A violation, or a missing file, is a `failed` cell with a reason starting `dockerfile ` (for example `dockerfile '/etc/passwd' must be relative to the implementation directory`, `dockerfile 'x' resolves outside the implementation directory`, `dockerfile not found: x`), decided before `docker build` and before any container or network exists. A symlink that stays inside the directory is allowed. This is the `http` counterpart of the `check_catalog` rule for manifest paths (closed #47, spec 010 R-20). Issue #63.
- **R-10 Output contract.** `results.json` stays `schemaVersion: 2` and gains no key. Nothing from `http` is written to `results.json`. The `http` result shape (engine export, load parameters) belongs to BT #30 and `perfratio#240`.

## Acceptance criteria

1. `registry.get("http").execution == "server"` and `registry.get("algorithm").execution == "runner"`; `check_catalog.py` gives the same output as before on the algorithms and ssg fixtures and on a manifest with `testTypes: ["http"]` and no runner. *Measured by:* `tests/test_registry.py`, `tests/test_check_catalog.py`.
2. Every case in `http_vectors.json` gives its expected verdict. *Measured by:* `tests/test_http_type.py`.
3. `tools/run_http.py` against a stub server returns `verified` for a correct json and plaintext, `failed` for a wrong body, `unsupported` for `db`, and never leaves a container. *Measured by:* `tests/test_run_http.py` (mocked Docker) and the Docker E2E.
4. The Docker E2E builds a fixture web implementation, verifies json and plaintext, fails a variant with a wrong body, and `docker ps` shows no `bench-http-` container afterwards. *Measured by:* `BENCH_E2E_DOCKER=1 pytest tests/test_run_http.py`, run in CI job `catalog-http-e2e`.
5a. An absolute override, a drive-qualified override, a `..` override, a trailing `/`, a backslash or NUL in the name, a symlink (file or directory) that escapes the implementation directory, and a `framework` that escapes it each give `failed` with the R-12 reason and no Docker call at all; a valid override in a subdirectory and a symlink that stays inside are built with that path. *Measured by:* `tests/test_run_http.py` (mocked Docker; each guard removed in turn makes a test fail).
5. `git diff` of `toolset/utils/results.py`, `toolset/utils/merge_results.py`, `toolset/utils/summary.py`, `tools/run_algorithm.py` shows no behaviour change (only the helper import in `run_algorithm.py`).

## Out of scope

- Load generation, timing, `concurrency` and `durationSeconds`, and the `http` result JSON (BT #30, `perfratio#240`).
- Stage B and C verification and databases (CW spec 001 follow-ups, `tools-dataset#1`).
- `catalog.json`, metadata mapping and implementation ids for CW (variants versus framework folders). That is a contract decision recorded as an open question in `plan.md`.
- Wiring `http` into `Benchmarker`, suites and `results.json`.
- Any change inside CW, perfratio, tools-dataset, `.product` or website-results.
