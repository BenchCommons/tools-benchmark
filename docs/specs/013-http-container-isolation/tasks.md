# 013 HTTP Service Container Isolation: Tasks

Spec: [spec.md](spec.md). Plan: [plan.md](plan.md). Issue: #62. Signed Conventional Commits; AI co-authorship only as a `Co-Authored-By:` trailer.

- [x] 1 Spec 013, plan, tasks; spec 011 R-3 points to it; ROADMAP row.
- [x] 2 `tools/http_runtime.py` and `tests/test_http_runtime.py` (R-2, R-4, R-5, acceptance 1).
- [x] 3 `tools/http_forward.py` and its tests (R-3, acceptance 4).
- [x] 4 `tools/docker_util.py` `remove_network` and tests.
- [x] 5 `tools/run_http.py` sequence, cleanup and options (R-1, R-7, R-8); `tests/test_run_http.py` with mocked Docker (acceptance 2).
- [x] 6 Fixture `probe` variant, Docker E2E and negative control (R-9, acceptance 3); CI job `catalog-http-e2e` already runs `tests/test_run_http.py`.
- [x] 7 README `http` bullet.
- [x] 7a Declared volumes as bounded tmpfs, `docker rm -fv` (R-10, acceptance 3a); fixture variants `volume`, `volume-wrong`, `volume-bad-port`.
- [x] 7b Seeded VOLUME paths fail before running (never-started seed check), one path rule (`//`, system and Docker-managed destinations), forwarder image without `VOLUME`, clear inspect timeouts (R-10, R-10a); fixture `volume-seeded`.
- [x] 7c Seed check fails closed on `docker cp` errors, malformed or truncated tar and timeouts; stops at the first file header; empty directories are not seeded (R-10 step 3).
- [x] 7d Issues #71 to #74: symlinked VOLUME refused, copy killed at once on early stop or interrupt, constant-memory parser with an entry cap, payload-free 4 GiB fixture.
- [ ] 8 After #59 merges: rebase onto the default branch and retarget the PR.
