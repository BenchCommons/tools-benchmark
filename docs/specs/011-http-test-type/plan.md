# 011 HTTP Test Type: Implementation Plan

**Goal:** implement spec 011: registry, `http_type`, stage A rules, `tools/run_http.py`, and keep `algorithm` as it is.

**Spec:** `spec.md`. Requirement ids (R-n) refer to it. Issue: #58.

## Global constraints

- Python 3.12, stdlib only for the verifier and the driver (no new dependency in the toolset image).
- No change to `results.json`, to the `algorithm` parser or to the markers parser.
- Commits: signed with the configured identity; AI co-authorship only as `Co-Authored-By`.

## Architecture

| Piece | File | Responsibility |
|---|---|---|
| Registry | `toolset/utils/test_type_registry.py` | data only: execution model, parameters, config keys (R-1) |
| Endpoint table and rules | `toolset/benchmark/test_types/http_type.py` | endpoint table (R-4), `verify_endpoint` (R-5), marker text (R-6). Pure: takes a `fetch` function, no Docker |
| HTTP client | `http_type.py` (`fetch`) | `urllib`, never raises |
| Process helpers | `tools/docker_util.py` | `kill_container`, `free_port`, `wait_for_port` (R-7) |
| Driver | `tools/run_http.py` | lifecycle (R-3), `raw.txt`, `result.json` |
| Checker | `tools/check_catalog.py` | runner rule from the registry (R-2) |
| Schema | `schema/benchmark_config.schema.json` | `http` needs `port` and one URL key (R-8) |
| Vectors | `tests/fixtures/http_vectors.json` | R-9 |
| Fixture catalog | `tests/fixtures/catalogs/web-frameworks/` | one Python stdlib server, variants `default` (correct) and `wrong` |

The registry sits in `toolset/utils/` next to `jsonschema_lite.py` because importing the `toolset.benchmark.test_types` package pulls in `requests` (through `results.py`) and the checker is stdlib only. `http_type.py` is a plain module in `test_types/` with no TechEmpower-derived class and no `requests` import.

## Contracts

### `result.json` of `tools/run_http.py`

```json
{
  "implementation": "python-stdlib",
  "variant": "default",
  "cell": {"endpoint": "json"},
  "status": "verified",
  "reason": null,
  "findings": [{"level": "warn", "message": "...", "url": "http://127.0.0.1:49152/json"}]
}
```

`status` is `verified`, `failed` or `unsupported`. There is no `results`, `mean` or `times` key. It is a driver output, not a `results.json` entry (R-10).

### Container naming

`bench-http-<12 hex>`. The driver kills it in a `finally`; CI and the E2E look for the prefix.

## Decisions

1. **Rules in BT, vectors shared.** Spec 010 R-12 says BT verifies `http`. CW already has a stage A verifier for its CI. Two implementations of one rule set can drift, so the rule set is pinned by a data file (R-9) instead of by shared code between repos. The alternative (BT imports CW code, or CW imports BT code) needs a version-pinned dependency between repos and is left to the maintainers.
2. **Registry is data only.** The checker must not import test type code (stdlib-only tool, no `requests`).
3. **`verified` is a driver outcome.** Reusing `ok` would suggest a measurement.
4. **No `test_type` inference.** TechEmpower-shaped configs have none; the driver takes the variant name (`--variant`, default `default`) and reads `tests[0][variant]` directly.
5. **Date cache check costs time.** `date_delay` defaults to 3 s as in CW; tests pass a stub clock.

## Open questions (not decided here)

1. One verifier or two? Rules in BT with vectors (this spec) or a shared package. Needs a maintainer decision and a CW spec.
2. CW implementation id: `<Language>/<framework>` or `<Language>/<framework>:<variant>`? It decides `catalog.json` `implementations`, the metadata file and `check_catalog` support for CW. Not specified by spec 010.
3. Where the `http` result lives in `results.json` once the engine exists (BT #30, perfratio#240).

## Status and blockers

Updated at the end of each task; see `tasks.md`.
