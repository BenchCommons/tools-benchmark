# 013 HTTP Service Container Isolation

- **Date:** 2026-11-29
- **Status:** implemented (draft PR). Stacked on PR #59 (spec 011); see Dependencies.
- **Repo:** `BenchCommons/tools-benchmark` (BT).
- **Issue:** [#62](https://github.com/BenchCommons/tools-benchmark/issues/62). Parent: #58, #29.
- **Related:** [spec 011](../011-http-test-type/spec.md) (R-3 server lifecycle, which this refines), spec 010 R-20 (catalog input is untrusted), spec 012 (catalog source lock, PR #61; no overlap).
- **Number:** 013 because 011 is spec 011 (#59) and 012 is the catalog source lock (#61).

## Context

The `http` test type starts the catalog's own image (catalog code). Before this spec `tools/run_http.py` ran `docker run -d --rm --name <n> -p 127.0.0.1:<host>:<port> <image>` ([#59 run_http.py](https://github.com/BenchCommons/tools-benchmark/blob/6a33c19c3c53fdd76d5b764a5214ecfaf70ed0b9/tools/run_http.py)): the default bridge network with full egress, default capabilities, a writable root, and no memory, CPU or pid limit. The `algorithm` driver already runs with `--network none`. A server needs inbound traffic on one port; nothing else.

Facts checked on Docker 29.9.3 (Docker Desktop, linux/aarch64), not assumed:

| Option | Result |
|---|---|
| `--network none` with `-p` | Cannot publish a port. Not usable for a server the host verifier must reach. |
| `--internal` network with `-p` on the service | The port is not reachable from the host (`curl` answers `000`). |
| bridge with `enable_ip_masquerade=false` and `-p` | The port works, but the container still reached `example.com` (the VM does the NAT). Not egress control. |
| service on an `--internal` network, plus a forwarder container on the default bridge and on that network, publishing on 127.0.0.1 | Host reaches the service through the forwarder (HTTP 200). Inside the service, `example.com` does not resolve and `1.1.1.1:80` is unreachable. **But** the network's gateway address belongs to the bridge in the host's (on Docker Desktop: the VM's) namespace, and a listener on `0.0.0.0:19999` in a `--network host` container answered at `172.19.0.1:19999` (found by the review of PR #69). |
| the same with `-o com.docker.network.bridge.inhibit_ipv4=true` on the internal network | The bridge gets no IPv4 address: the host listener is unreachable from every address tried (network `.1`, `.2`, `172.17.0.1`, `192.168.65.254`, `169.254.169.254`), the forwarder still reaches the service and the host still gets HTTP 200. |

## Goal

The catalog's service container cannot start a connection to anything, cannot gain privileges, cannot write outside small tmpfs mounts, and cannot use unbounded memory, CPU or processes, while the host verifier still reaches it on a loopback port, exactly as before.

## Requirements

- **R-1 Two containers per cell.** The **service** (the catalog image, untrusted) and the **forwarder** (`tools/http_forward.py` in a stock Python image, BT's code). A fresh internal network per cell connects them. Names: service `bench-http-<id>`, forwarder `bench-http-<id>-fwd`, network `bench-http-net-<id>`.
- **R-2 Network.** The network is created with `docker network create --internal -o com.docker.network.bridge.inhibit_ipv4=true`: no outbound route, no DNS out, and no host-side address on the bridge, so nothing listening on the host or the Docker VM is reachable; IPv6 is not enabled on it. The service is attached to it only, with alias `service`, and publishes nothing (no `-p`, `-P`, `--expose`). The forwarder is created on the default `bridge` (so that Docker can publish its port), publishes `127.0.0.1:<host-port>:<config port>` and is then attached to the internal network. The host verifier talks to `http://127.0.0.1:<host-port>`; the port mapping, free-port choice and result contract are those of spec 011.
- **R-3 Forwarder.** `tools/http_forward.py <listen-port> <target-host> <target-port>` accepts connections on all addresses of its own container, connects only to its one target (5 s timeout; on failure it closes the client connection so the verifier retries) and copies bytes both ways. It parses nothing, keeps no state and uses only the standard library. It is mounted read-only into the container; the image is `python:3.12.11-slim-bookworm`, overridable with `--forwarder-image` (a tagged image).
- **R-4 Service hardening.** Every service `docker run` has: `--cap-drop ALL` (no `--cap-add`); `--security-opt no-new-privileges`; `--read-only` with `--tmpfs /tmp:rw,exec,nosuid,nodev,size=64m`, `/var/tmp` (same) and `/run:rw,noexec,nosuid,nodev,size=16m` (Docker's `--tmpfs` is `noexec` unless `exec` is given); `--memory <m> --memory-swap <m>` (default `1g`); `--cpus <c>` (default `2`); `--pids-limit <n>` (default `512`). No `--privileged`, devices, extra volumes, host namespaces or user override. The defaults are changed with `--memory`, `--cpus`, `--pids-limit` (validated before any Docker call).
- **R-5 Forwarder hardening.** The forwarder gets the same options with its own limits (`64m`, `0.5` CPU, `64` pids), `--user 65534:65534` and a `/tmp` tmpfs. It is the only container with a route out (it sits on the default bridge); it runs only BT's script and has no secrets or mounts besides that script.
- **R-6 Justified exceptions.** `/tmp`, `/var/tmp` and `/run` are writable tmpfs because servers need a place for sockets and temporary files; they are bounded, `nosuid` and `nodev`. `/tmp` and `/var/tmp` carry an explicit `exec` (Docker would otherwise mount them `noexec`), because runtimes with a JIT (Node, JVM) and some native extensions execute from there; `/run` stays `noexec`. The service keeps the image's own user (low ports still bind: Docker sets `net.ipv4.ip_unprivileged_port_start=0`). An implementation that needs more (a writable root, more memory) fails with its own reason; widening the policy is a change to this spec, not a per-catalog switch.
- **R-7 Lifecycle and cleanup.** Order: build; make sure the forwarder image is present (pull it if not, 600 s) so that nothing runs while it downloads; create network; start service; create forwarder; connect it to the network; start it; wait for an HTTP answer through the forwarder (a connection the forwarder accepts but cannot complete does not count); verify; then, always (success, failure, timeout, any step failing, `SIGTERM`, Ctrl-C): `docker rm -f` the service and the forwarder (which also removes a container created but never started, which `docker kill` and `--rm` do not), then remove the network (retried until the containers are gone). Further `SIGINT`/`SIGTERM` are ignored during cleanup. A `SIGTERM` makes the driver exit with 143. Nothing named `bench-http-*` remains.
- **R-8 Failure reasons.** A failing Docker step ends the cell as `failed` with `docker <step> failed (exit N): <last stderr line>` (`docker run failed`, `docker network create failed`, ...). A Docker step that times out ends with `timeout: docker <step> exceeded <n> s` (for example `docker create`, `docker network create`); the build keeps spec 011's `timeout: build exceeded <n> s`. Everything else about `raw.txt`, `result.json`, markers and exit codes is unchanged (spec 011 R-6, R-10).
- **R-9 Isolation probe.** The fixture catalog has a `probe` variant whose server answers the right body only if, inside its container: `CapEff` is 0, `NoNewPrivs` is 1, the root is not writable, `/tmp` is writable, memory and CPU have cgroup limits and the pids limit is at most 1024 (GitHub's Ubuntu runners give every container a larger default pids limit), there is no default route, and neither a TCP connection to `1.1.1.1:80` nor a DNS lookup succeeds. `python3 server.py --probe` prints the failing checks, which gives a control run without isolation.

## Acceptance criteria

1. The `docker run` argument list of the service and the `docker create` list of the forwarder contain every option of R-2, R-4 and R-5, and leaving any one of them out fails a test. *Measured by:* `tests/test_http_runtime.py` and `tests/test_run_http.py` (mocked Docker; checked by mutating each option out).
2. The sequence of Docker commands, the cleanup order (containers before network) and the cleanup after each failing step are as in R-7. *Measured by:* `tests/test_run_http.py`.
3. With Docker, the `probe` variant is `verified` through `tools/run_http.py`; a container under the policy cannot connect to a listener on the host network at any of the network `.1`/`.2`, `172.17.0.1`, `192.168.65.254`, `169.254.169.254` (this fails without `inhibit_ipv4`); `/tmp` can execute a binary and `/run` cannot; a `SIGTERM` to the driver and a created-but-never-started container leave nothing behind; on a plain `docker run` the same image fails each check, and removing any one option of the policy from an otherwise isolated run makes exactly that check fail; the default variant still verifies, a wrong body still fails, a closed port still fails, and no `bench-http-*` container or network is left. *Measured by:* `BENCH_E2E_DOCKER=1 pytest tests/test_run_http.py` (CI job `catalog-http-e2e`).
4. `tools/http_forward.py` copies a request and a response, closes the connection while its target is down, and rejects bad arguments. *Measured by:* `tests/test_http_runtime.py`.
5. `results.json`, the `algorithm` driver and the parser are unchanged. *Measured by:* `git diff` of those files is empty.

## Out of scope

- Hardening the Docker build of the catalog's Dockerfile (the daemon builds it, as for every catalog test type), and the `algorithm` and `datarate` runtime policies.
- Load generation, timing and the `http` result JSON (BT #30, `perfratio#240`): the load generator will need to reach the same loopback port, which this design keeps.
- Per-catalog overrides of the policy, seccomp or AppArmor profiles, gVisor or rootless runtimes.
- Stage B and C endpoints that need a database (a database container would be a second service on the internal network; that is a follow-up with tools-dataset#1).

## Dependencies

Stacked on PR #59 (`matbrgz/generic-execution-rules`, head `6a33c19`): it changes `tools/run_http.py`, `tools/docker_util.py`, the fixture catalog and spec 011 from that head. **This branch must be rebased onto the default branch after #59 merges** (`git rebase --onto master 6a33c19`); until then the PR targets #59's branch. It does not touch PR #61 (spec 012) and conflicts with it only in the `README.md` paragraph both edit, and in `ROADMAP.md` rows (adjacent lines).
