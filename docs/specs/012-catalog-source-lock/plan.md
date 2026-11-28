# 012 Catalog Source Lock: Plan

## Design

- `toolset/utils/catalog_source.py` (stdlib only) holds the lock loader and validator, `materialize`, `verify`, manifest loading with the built-in `ssg` manifest, the index check, `describe` (the `catalog` object) and `merge_provenance`. `tools/catalog_lock.py` is its command line. The module imports only `jsonschema_lite`, so the launcher, CI and the toolset container share one implementation.
- The toolset runs in a container whose only source mount is the tool checkout, so the launcher parses `--catalog`, `--catalog-dir`, resolves or materializes the host directory and mounts it at `/catalog`, read-only. Inside the container `--catalog-dir` is a plain path, which keeps `run-tests.py` usable without Docker.
- `run-tests.py` calls `catalog_source.preflight` once (R-6) and hands the result to `BenchmarkConfig` as `catalog_provenance`; a `BenchmarkConfig` built without it (tests, `--parse`) calls `describe`.
- `environment.generator_versions` and `results.py` read `config.lang_root` instead of `FWROOT/frameworks`; the parameter is optional so existing callers keep working.
- CI uses one composite action so the four jobs that need the catalog share the pin, the credentials rule and the verification.

## Decisions

1. **`lock` has three values, `dirty` is separate.** `unlocked` covers every run that is not the locked commit, including a dirty tree at another commit; `dirty` the boolean still says whether the tree had changes. A run is `locked` only if both the commit and the tree match.
2. **Commit comes from git, never from the lock.** A directory inside another repository returns no commit instead of the parent's.
3. **Read-only mount.** The toolset builds from the catalog and writes results under the tool checkout. `--new` scaffolds a generator inside the catalog, so the launcher mounts read-write for that flag only. `--help` and `--clean` need no catalog and never fetch one. An interrupted first fetch leaves an empty `.git`, which `materialize` recognizes and fetches into again.
4. **Index check runs catalog code by design.** The same trust as building its Dockerfiles; locked catalogs are pinned commits.
5. **Merge rule is refuse, not warn.** Mixed commits would give rankings of two sources; the alternative (merge and mark) was not chosen.

## Conflicts with open work

- PR #59 (spec 011) adds `docs/specs/011-*`, a CI job, `toolset/utils/test_type_registry.py` and edits `ROADMAP.md`, `README.md` and `ci.yml`. This spec uses number 012, touches none of its files except `README.md`, `ROADMAP.md` and `ci.yml` at different lines; a textual merge may need a manual resolution of adjacent hunks. `RUNNABLE_TEST_TYPES` here is a constant; when the registry lands it should be derived from it.

## Status and blockers

- Done: R-1 to R-11 for `ssg`, unit and workflow tests, CI jobs rewritten.
- Verified locally: `catalog_lock.py materialize` against GitHub at the pinned SHA, `preflight` and `describe` on that checkout (`locked`, clean), `build_index.py --check` passes on it.
- Not verified locally: a full `./ssgberk` run. Docker was not running on the machine that prepared this change, so the container mount, the read-only mount and the smoke run are checked only by the remote CI jobs.
- Not done and not claimed: result equivalence with the submodule era (needs a comparison run), `catalog.json` in `catalog-ssg`, other catalogs through `./ssgberk`.
