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
4. **Catalog code runs only in a sandbox.** Reviewing the first version showed the index command running inside the toolset container, which has `docker.sock` (root-equivalent on the host) and mounts the tool checkout. It now runs in a separate container started by the launcher (spec R-6). The sandbox is a host-side `docker run`, because the toolset cannot name host paths for a nested bind mount. The toolset keeps only the file-exists check. `tools/check_catalog.py` still runs `index.check` through the shell on the machine that runs it (spec 010 R-20, documented); it is for catalog CI, not for the toolset.
5. **Merge rule is refuse, not warn.** Mixed commits would give rankings of two sources; the alternative (merge and mark) was not chosen. An unknown commit is refused too: `None == None` must not count as one source.
6. **Complete-string validation.** The schema keeps portable `^...$` patterns, but Python's `$` matches before a trailing newline, so `validate_lock` also uses `re.fullmatch`.

## Conflicts with open work

`git merge-tree` of this branch with PR #59 (`matbrgz/generic-execution-rules`, spec 011) reports one textual conflict, in `README.md`: both PRs rewrite the single "Not there yet:" line of the catalog-contract section. `ci.yml` and `ROADMAP.md` merge cleanly (checked with `git merge-tree --write-tree`). Nothing is copied between the PRs. Whichever merges second resolves that line to:

> Not there yet: per-catalog suites, load generation for `http`, a `catalog.json` in `catalog-ssg` (BT keeps a built-in `ssg` manifest meanwhile), and the perfratio engine (#30). `./ssgberk` still measures only the `datarate` test type. [rest of #59's sentence about `catalog-algorithms` and tools-dataset#1 unchanged]

keeping this PR's "Catalog source (spec 012)" section above it and #59's other README edits. There is one semantic dependency, not a conflict: `RUNNABLE_TEST_TYPES` (`toolset/utils/catalog_source.py`) is a constant here; after #59 lands it should be derived from `toolset/utils/test_type_registry.py` (`execution == "runner"` types the toolset runs end to end) so the two lists cannot drift. Second point, resolved on #59's side: #59's `catalog-http-e2e` checkout now has `persist-credentials: false` (#59 commit `6a33c19`, with its own stdlib test `tests/test_ci_http_job.py`), so the workflow guard of this PR, `tests/test_workflow.py::test_no_checkout_persists_credentials`, passes on a tree that has both PRs. This PR contains none of #59's changes; #59 is a separate branch and was not edited from here.

Counts, kept apart because they measure different trees (`pytest -q`, Python 3.12):

| Tree | Result | Where |
|---|---|---|
| This PR, code at `703a6b6` (later commits change docs, tests and `merge_provenance` only) | 651 passed, 5 skipped | local, and the hosted `toolset` job (identical) |
| This PR before PyYAML was pinned (`9e561ed`) | 625 passed, 6 skipped | hosted `toolset` job: `tests/test_workflow.py` was skipped as a whole because `requirements-dev.txt` had no PyYAML |
| This PR head `fde61e8` | 664 passed, 5 skipped | local |
| Scratch experiment, not a PR: `fde61e8` merged with #59 `6a33c19` by `git merge-tree`, the one `README.md` conflict resolved by hand as described above, nothing else changed | 760 passed, 10 skipped, 0 failed | local |

The experiment tree is a throwaway copy. The README resolution is a manual edit that exists only there; whichever PR merges second must redo it as written above.

## Status and blockers

- Done: R-1 to R-11 for `ssg`, unit and workflow tests, CI jobs rewritten.
- Verified locally: `catalog_lock.py materialize` against GitHub at the pinned SHA, `preflight` and `describe` on that checkout (`locked`, clean), `build_index.py --check` passes on it.
- Not verified locally: a full `./ssgberk` run. Docker was not running on the machine that prepared this change, so the container mount, the read-only mount and the smoke run are checked only by the remote CI jobs.
- Not done and not claimed: result equivalence with the submodule era (needs a comparison run), `catalog.json` in `catalog-ssg`, other catalogs through `./ssgberk`.
