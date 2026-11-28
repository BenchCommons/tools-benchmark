# 0001. Catalogs are pinned by a lock file, not by Git submodules

- **Status:** Accepted (implemented by spec 012; issue [#60](https://github.com/BenchCommons/tools-benchmark/issues/60))
- **Date:** 2026-11-28
- **Supersedes:** the submodule decision in [spec 010](../specs/010-catalog-contract/spec.md) (R-17, "submodules under `catalogs/<name>/`", and Migration steps 2 and 5). Spec 010 is not rewritten; it stays as the record of that decision.

## Context

BT got its catalog from the `frameworks/` Git submodule. That ties a tool checkout to one catalog, needs `--recurse-submodules` for clones and `submodules: true` in every workflow, and spec 010 R-17 extended the idea to one submodule per catalog. Three catalogs exist (`catalog-ssg`, `catalog-algorithms`, `catalog-web-frameworks`) and only `ssg` can run through `./ssgberk`. `--catalog-dir`, also in R-17, was never implemented: the runner hard-coded `frameworks/` and the Docker toolset only saw the tool checkout. Spec 010 R-19 defines a `catalog` provenance object for `results.json` that was not implemented either.

## Decision

1. `catalogs.lock.json` in the tool repository maps each catalog id to a repository under `github.com/BenchCommons` and a full 40-character commit SHA. Branches and tags are not accepted, because they move.
2. Only catalogs that `./ssgberk` can run are marked `runnable`. A catalog with no `catalog.json` at its locked commit, or with a test type the toolset cannot run, is locked for reference and refused at run time.
3. `./ssgberk` takes `--catalog-dir PATH` and mounts it read-only at `/catalog` in the toolset container. Without it, the launcher fetches the locked commit into `.catalogs/<id>`. CI checks the pin out in a separate step without persisted credentials and fails unless `git rev-parse HEAD` equals the lock.
4. `results.json` records what actually ran: the commit that `git rev-parse HEAD` reports in the checkout, plus how it relates to the lock. Result files of one catalog from different commits are not merged.
5. The `frameworks/` gitlink and `.gitmodules` are removed in the same change that makes the replacement path work. The pinned `ssg` commit is the one the submodule pointed at.
6. Datasets are pinned separately; their contract is owned by [tools-dataset#1](https://github.com/BenchCommons/tools-dataset/issues/1).

## Consequences

- A fresh clone needs no submodule step, but the host needs `git` and `python3` for the first run (or an explicit `--catalog-dir`).
- Moving a catalog pin is a reviewed change to one file, and the result file says which commit it measured.
- Local catalog work is a plain `--catalog-dir` run; it is recorded as `unlocked` or `dirty`, never as the locked source.
- Result equivalence with the submodule era is not claimed here. It needs a recorded comparison on the same commit (spec 012, Status).
- `catalog-ssg` still has no `catalog.json`; the built-in `ssg` manifest in BT stays until that exists (spec 010, Migration step 5).
