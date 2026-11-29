# 012 Catalog Source Lock

- **Date:** 2026-11-28
- **Status:** implemented for `ssg` (draft PR for #60). Not done: see `plan.md`, Status and blockers.
- **Repo:** `BenchCommons/tools-benchmark` (BT).
- **Issue:** [#60](https://github.com/BenchCommons/tools-benchmark/issues/60). Parent: #29. Decision: [ADR 0001](../../adr/0001-pinned-catalog-sources.md).
- **Related:** [spec 010](../010-catalog-contract/spec.md) R-17, R-19 (selection and provenance, implemented here), #52 (catalog names, problem and method metadata), tools-dataset#1 (benchmark inputs), spec 011 (http test type, open PR #59, no overlap).

## Context

See the ADR. What the code did before this spec, checked on `master` `a5b4f3e`:

| Area | State |
|---|---|
| Source | `frameworks/` Git submodule at `catalog-ssg` `0012b37` |
| Selection | none. `BenchmarkConfig.lang_root` was `FWROOT/frameworks`; `./ssgberk` mounted only the tool checkout |
| Provenance | `results.json` had `git` (the tool's commit) and no catalog identity |
| CI | `submodules: true` in four jobs |
| `catalog.json` | none of the three catalog repos has one at its default branch |

## Requirements

- **R-1 Lock file.** `catalogs.lock.json` at the repository root has `schemaVersion: 1`, `default` (a runnable id) and `catalogs`, a list of entries `{id, repository, commit, contract, testTypes, runnable, reason?, note?}`. The format is `schema/catalogs.lock.schema.json`.
- **R-2 Validation.** `python3 tools/catalog_lock.py validate` (CI `toolset` job) and every load of the lock enforce, on the complete string (no trailing newline or other trailing characters): unique ids from the known set (`ssg`, `algorithms`, `web-frameworks`); `repository` is `https://github.com/BenchCommons/<name>` where `<name>` starts with a letter or digit, uses only letters, digits, `.`, `_` and `-`, and does not end in `.git` (so `.`, `..` and `.git` are refused); `commit` is exactly 40 lowercase hex characters; `contract` is `built-in`, `manifest` or `none`; unknown keys are refused.
- **R-3 Runnable.** An entry is `runnable: true` only if `testTypes` is non-empty, every type is one `./ssgberk` runs (today `datarate`) and `contract` is not `none`; `built-in` exists only for ids BT has a manifest for (`ssg`). A non-runnable entry has a `reason`. `default` must be runnable. Locked today: `ssg` (runnable, built-in manifest), `algorithms` and `web-frameworks` (not runnable, reasons recorded).
- **R-4 Selection.** `./ssgberk --catalog-dir PATH` runs that checkout: the launcher mounts it read-only at `/catalog` and passes `--catalog-dir /catalog`; `BenchmarkConfig.lang_root` is that directory. Without `--catalog-dir`, the launcher runs `tools/catalog_lock.py materialize <id>` (id from `--catalog`, default `ssg`), which fetches the locked commit into `.catalogs/<id>`. `materialize` reuses a clean checkout already at the commit, and never deletes or overwrites a directory that is not one. A folder `frameworks/` from the submodule era is not read unless named with `--catalog-dir`.
- **R-5 CI pin.** Workflows check the catalog out with `.github/actions/checkout-catalog`: `actions/checkout` of the locked repository at the locked SHA into `.catalogs/<id>`, `persist-credentials: false`, then `tools/catalog_lock.py verify`, which fails unless `HEAD` equals the lock and the tree is clean. The `./ssgberk` steps pass `--catalog-dir .catalogs/<id>`. No workflow uses submodules.
- **R-6 Refusals and index.** Before building anything the toolset (`--parse`, `--clean` and `--new` excepted) refuses: a `--catalog` id that is not locked or not runnable; a directory that does not exist; a `catalog.json` that does not validate or whose `contractVersion` is outside the supported range; a catalog whose `name` differs from `--catalog`; a catalog with a test type the toolset cannot run; an index file that is missing. **No program named by the catalog runs in the toolset container**, which has the Docker socket and the tool checkout (the catalog's Dockerfiles are still built by the Docker daemon, as before). Reading the checkout's git state is hardened: every `git` call overrides `core.fsmonitor`, `core.hooksPath`, `core.sshCommand` and `protocol.ext.allow`, and the working tree is inspected (`git status`) only when the checkout's own git config holds plain keys only (core layout keys, `remote.*.url|fetch`, `branch.*`, `user.*`, `gc.auto` and similar); with any other key, such as `filter.*`, `diff.*`, `include.*` or `core.pager`, `dirty` is `null` and the run is `unlocked`. The catalog's `index.check` command (`python3 tools/build_index.py --check` for the built-in `ssg`) runs only through `tools/index_check.py`, which `./ssgberk` starts before the toolset in a throwaway container with `--network none`, `--cap-drop ALL`, `--security-opt no-new-privileges`, a read-only root file system, `--pids-limit`, `--memory`, the caller's uid, no Docker socket, no environment passthrough, and only `toolset/`, `tools/`, `schema/`, `catalogs.lock.json` and the catalog mounted, all read-only (not the tool checkout's `.git`). A failing check, or a failure to run it, stops the run before the toolset starts (fail closed). `--no-index-check` skips both the isolated check and the toolset's file check. Calling `catalog_source.run_index_check` or `tools/index_check.py` outside that sandbox executes catalog code on the host (spec 010 R-20).
- **R-5a Credentials.** Every `actions/checkout` step, including the tool repository's and the composite action's, sets `persist-credentials: false`, so no token is left in a `.git/config` that the toolset container mounts. No workflow passes `GITHUB_TOKEN` to a catalog step.
- **R-7 Built-in manifest.** While `catalog-ssg` has no `catalog.json`, BT uses its built-in `ssg` manifest (spec 010 plan). A `catalog.json` in the checkout wins.
- **R-8 Provenance.** `results.json` (still `schemaVersion: 2`) gains `catalog: {name, commit, contractVersion, lock, lockedCommit, dirty}`:
  - `name` and `contractVersion` come from the manifest in use; `commit` is `git rev-parse HEAD` in the directory that ran, and `null` when that directory is not itself the top level of a git checkout (a folder inside another repository does not inherit the parent's commit). The lock's value is never written as `commit`.
  - `lockedCommit` is the lock's commit for `name`, or `null` when `name` is not locked or the lock cannot be read.
  - `lock` is `locked` (HEAD equals `lockedCommit`, tree inspected and clean), `dirty` (HEAD equals `lockedCommit`, uncommitted changes) or `unlocked` (every other case: another commit, an id that is not locked, no git checkout, an unreadable lock, a tree that could not be inspected). `dirty` is the tree state, or `null` when unknown: `git status --porcelain` plus files hidden with assume-unchanged or skip-worktree (`git ls-files -v`). Untracked files ignored by a committed `.gitignore` or `.git/info/exclude` are not counted, so `locked` means "clean as git reports it" and is not a proof against a `.git` directory its author controls; that directory is trusted for this claim but never for execution (R-6). `verify` and `materialize` treat an unknown tree state as a violation, and `materialize` refuses to fetch into an empty repository whose git config is not plain.
  - `--parse` keeps the stored `catalog`; a run stored before this spec gets `null`, not the current checkout.
- **R-9 Merging.** `merge_results` refuses, without writing anything: inputs of different catalogs; inputs of one catalog at different `commit`s; any input whose `commit` is missing, `null` or not 40 lowercase hex characters (unknown source identity is never treated as equal, so two runs from distinct non-git directories cannot merge); a mix of inputs with and without a `catalog` object; inputs with different or non-integer `contractVersion`; and inputs with different or malformed `lockedCommit` (they were judged against different locks). Inputs that all lack `catalog` (results from before this spec) merge as before. The merged `lock` is the weakest of the inputs (`unlocked` over `dirty` over `locked`); the merged `dirty` is `null` when any input's tree state is unknown, and otherwise `true` if any input was dirty.
- **R-10 Datasets.** Dataset pins are not part of the lock and are not duplicated here; their contract is tools-dataset#1.
- **R-11 Migration.** The `frameworks` gitlink and `.gitmodules` are removed by the same PR. The `ssg` pin is the commit the gitlink had (`0012b37935310768134516f45f3c21c160f8a767`).

## Acceptance criteria

1. The committed lock validates, and each invalid shape in R-2 and R-3 is refused with a message naming it. *Measured by:* `tests/test_catalog_source.py` (including trailing-newline, `.`, `..`, `.git` and `x.git` cases).
2. `materialize` yields exactly the locked commit from a local remote, reuses a clean checkout, and refuses a foreign, dirty or wrong-commit directory without changing it. *Measured by:* the same file.
3. A catalog with an unsupported test type, an unsupported `contractVersion`, a wrong name or a missing index file is refused before the toolset builds anything; a stale index stops `./ssgberk` before the toolset starts, and the index command never runs in the toolset process (a marker-file test) but in a container whose arguments have no network, no socket, no capabilities and only read-only mounts (a fake-docker test of the launcher). *Measured by:* the same file (`run-tests.main` with the algorithms fixture).
4. `results.json` carries `catalog` with the actual commit, `locked`, `dirty` and `unlocked` are produced as defined, and `--parse` does not claim the current checkout. *Measured by:* the same file.
5. `merge_results` refuses conflicting commits, different catalogs, unknown commits and legacy/provenance mixes, and writes nothing. *Measured by:* the same file.
6. No workflow mentions submodules, every `./ssgberk` step uses the locked checkout action and `--catalog-dir`, and `.gitmodules` is gone; every checkout step has `persist-credentials: false`. *Measured by:* `tests/test_workflow.py`.
7. CI `smoke` and `quality` jobs run `./ssgberk` on the separately checked-out pinned commit. *Measured by:* the remote checks of the PR.

## Out of scope

- A `catalog.json` in `catalog-ssg`, and removing the built-in manifest (spec 010, Migration steps 3 and 5).
- Running `algorithms` or `web-frameworks` through `./ssgberk`, per-catalog suites, `--catalog` for names that are not locked (#52).
- Dataset pins (tools-dataset#1) and the perfratio result shape (#30).
- Any claim that results equal those of the submodule era; that needs a comparison run on the same commit and is not made here.
