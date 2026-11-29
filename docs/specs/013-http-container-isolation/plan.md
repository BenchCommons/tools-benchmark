# 013 HTTP Service Container Isolation: Plan

Spec: [spec.md](spec.md). Issue #62.

## Design

- `tools/http_runtime.py` (stdlib, pure) builds every `docker` argument list: `service_args`, `forwarder_create_args`, `network_create_args`, `network_connect_args`, `start_args`, plus `Limits`, the one place that validates memory, CPU and pid limits. Tests assert the lists without Docker.
- `tools/http_forward.py` is the forwarder process. It is a script and not an image so that no image of ours has to be built or published; it is mounted read-only into a stock Python image (the tag already used by the fixture catalog).
- `tools/run_http.py` `run_container` runs the sequence of R-7 and keeps a list of what it created, so one `finally` removes exactly that, in order. `tools/docker_util.py` gains `remove_network` (retries while `--rm` is still removing the containers).
- Why a forwarder and not a single container: an internal network has no route out but also cannot publish a port, and `--network none` cannot publish either (see the table in the spec). A bridge without masquerade did not stop egress on Docker Desktop. The forwarder is the smallest thing that keeps the host-side contract (a loopback port) while leaving the untrusted container without a way out.

## Decisions

1. **Untrusted code never has a route out, and the bridge has no host address; BT's forwarder does have a route out.** The forwarder is on the default bridge, so it could in principle open connections. It runs only a 60-line script that connects to one fixed target, is hardened like the service, and has no secrets. The service cannot use it as a pivot: the forwarder only forwards its published port to the service itself.
2. **One policy, no per-catalog switches.** An implementation that cannot run under the policy fails with its reason. Widening the policy is a change to the spec.
3. **`exec` stays allowed on `/tmp`** (spec R-6); everything else on the root is read-only.
4. **Probe in the fixture, not in the driver.** The driver cannot see inside the container; a fixture that tests its own surroundings proves the policy was applied, and its `--probe` mode gives a negative control.
5. **No new result keys.** The policy is a property of how the cell ran, not a measurement; `result.json` is unchanged.

## Conflicts with open work

- PR #59 is the base. When it merges, rebase this branch onto the default branch.
- PR #61 (spec 012) edits `README.md` (the catalog-contract section) and `ROADMAP.md`; this branch edits the `http` bullet and one `ROADMAP.md` row. Expect an adjacent-hunk conflict in whichever merges second; nothing is copied between them.

## Status and blockers

- Review of PR #69 (independent, read-only, with Docker) found: the bridge's host-side address let the service reach host listeners (fixed with `inhibit_ipv4`, regression test fails without it); `/tmp` was `noexec` despite the spec (fixed, checked for real); `SIGTERM` leaked both containers and the network, and a created-but-not-started forwarder was not removed (fixed: signal handler, `docker rm -f`); unclear timeout messages (fixed); the forwarder image could download for 10 min while the service ran (pulled first now). Accepted and documented: other bridge containers can reach the forwarder's port (inbound only), the forwarder has no connection cap (a hostile service can only fail its own cell).
- Second review finding (medium): a Dockerfile `VOLUME` bypassed the read-only root and the tmpfs bounds, and its anonymous volume could outlive cleanup. Fixed by R-10 (each declared path gets a bounded tmpfs, odd paths fail closed) and `docker rm -fv`. Mounting tmpfs was chosen over refusing images with `VOLUME`, because official base images (for example `postgres`, `mongo`) declare volumes and catalogs build on them; the bound is per volume, by count and by the memory limit.
- Third review (medium and low): an empty tmpfs silently hid files the image ships at a `VOLUME` path; `//data`, `/proc`, `/sys`, `/dev` and Docker-managed files were accepted as volume paths; a custom `--forwarder-image` could declare a `VOLUME`; a volume-inspect timeout gave an unclear message. Fixed by R-10 steps 1 to 4 and R-10a. Preserving seeded files was tried (tmpfs-backed named volume) and rejected, see R-10.
- Fourth review (medium): the seed check ignored `docker cp` failures (stderr dropped, exit code unused, tar errors counted as empty), so a daemon or copy failure could pass a seeded image as safe; reproduced with a PATH shim. Now only the missing-path error is empty, everything else fails closed, reading stops at the first file header, and each copy has a 120 s timeout (R-10 step 3).
- Issues #71 to #74 (review of `34b0fd9`): a symlinked VOLUME hid its target's files (#71, now refused); cleanup waited up to 30 s for a still-running `docker cp` (#72, now killed at once); tarfile kept every member, 400,000 directories took about 70 s and 223 MB (#73, now a block parser with constant memory and a 50,000-entry cap); the 4 GiB fixture used `tarfile.addfile` without data, which Python 3.15 refuses (#74, now `TarInfo.tobuf`). Python 3.15 is not a supported runtime of this repo (CI and the toolset image use 3.12); the seed-check tests were also run on 3.15.2 and pass.
- Done: R-1 to R-10a. Verified with Docker 29.9.3 (Docker Desktop, linux/aarch64): the probe is `verified` under the policy, the plain control fails every check, and removing any single option makes that check fail; default, wrong, probe and bad-port variants leave no container or network.
- Not verified here: Linux x86_64 with the host Docker engine (CI job `catalog-http-e2e` does it), rootless Docker, and a catalog image that needs a writable root.
