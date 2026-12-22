# 012 Catalog Source Lock: Tasks

Commits are signed with the configured identity; AI co-authorship goes only in a `Co-Authored-By:` trailer. Test command: `python3 -m pytest -q` and `ruff check toolset tests tools`.

- [x] **Task 1: Lock format.** `catalogs.lock.json`, `schema/catalogs.lock.schema.json`, `toolset/utils/catalog_source.py` (validation), `tools/catalog_lock.py validate|list|get`. Tests: `tests/test_catalog_source.py` (format).
- [x] **Task 2: Materialize and verify.** `materialize`, `verify`, `checkout_state`; no deletion. Tests with a local git remote.
- [x] **Task 3: Selection.** `--catalog`, `--catalog-dir`, `--no-index-check` in `run-tests.py`; `ssgberk` launcher mount; `lang_root` and `generator_versions` use the selected directory; `preflight` refusals and the index check.
- [x] **Task 4: Provenance and merging.** `catalog` in `results.json`, `--parse` rule, `merge_results` refusal.
- [x] **Task 5: CI.** `.github/actions/checkout-catalog`, four jobs moved off submodules, `catalog_lock.py validate` in the `toolset` job.
- [x] **Task 6: Remove the submodule.** `frameworks` gitlink and `.gitmodules` removed after Tasks 3 and 5 worked; README and `AGENTS.md` updated.
- [x] **Task 6a: Review hardening.** Index command in an isolated container (`tools/index_check.py`), `persist-credentials: false` everywhere, fail-closed merge on unknown commits, complete-string lock validation.
- [ ] **Task 7: Equivalence.** Run the same cell on the pinned commit through the old and the new path and record the comparison. Not claimed until done.
- [ ] **Task 8: Follow-ups.** `catalog.json` in `catalog-ssg` (then drop the built-in manifest), derive `RUNNABLE_TEST_TYPES` from the spec 011 registry, per-catalog suites (#52, #53).
