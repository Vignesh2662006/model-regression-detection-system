# Docker Execution Worker Security Architecture

Customer Docker images are treated as **untrusted third-party code**.

## 1. Defense-in-Depth Layers

| Layer | Enforcement |
|---|---|
| **Control Plane Isolation** | The FastAPI API container contains **no Docker binary** and **no Docker socket mount**. It can only write metadata and enqueue jobs to Redis. |
| **No Direct Daemon Exposure** | The Docker daemon is never exposed over TCP/HTTP. |
| **No Shell Execution** | All Docker CLI calls use list-form `subprocess.run(..., shell=False)`. All image repos, tags, digests, endpoint paths, and env var names are strictly validated against allowlist regexes to block flag injection. |
| **Immutable Digest Pinning** | Worker enforces `registry/repository@sha256:<64 hex chars>` when `WORKER_REQUIRE_DIGEST=true` and verifies `RepoDigests` post-pull. |
| **Ephemeral Registry Auth** | Each pull runs inside a temporary `DOCKER_CONFIG` directory using `--password-stdin`, logs out, and deletes the directory immediately. |
| **Container Runtime Hardening** | `--cap-drop ALL`, `--security-opt no-new-privileges`, `--cpus`, `--memory`, `--memory-swap`, `--pids-limit`, `--read-only`, `--tmpfs /tmp:rw,noexec,nosuid,size=64m`, ephemeral `127.0.0.1` port binding, no `--privileged`, no host filesystem mounts, no Docker socket mount. |
| **Network Isolation** | Dedicated bridge network (`mrds-eval-isolated`) created with `com.docker.network.bridge.enable_icc=false` so concurrent tenant containers cannot communicate with each other. |
| **SSRF & Metadata Guard** | Callback and Slack webhook URLs reject cloud metadata hosts (`169.254.169.254`, `metadata.google.internal`) and private/link-local IPs in production. |
| **Egress Hardening (Production)** | On worker VMs, apply `iptables`/`nftables` or cloud security-group egress rules blocking `169.254.169.254/32`, RFC1918 host management subnets, and DB/Redis CIDRs while permitting only required external LLM API endpoints. |
| **Stronger Sandbox Runtimes** | For multi-tenant SaaS hosting hostile images, run the execution worker on **dedicated ephemeral VMs** or use a sandboxed OCI runtime (**gVisor `runsc`**, **Kata Containers**, or **Firecracker**). |
| **Log & Slack Hygiene** | Container logs are truncated and scanned to redact obvious credential patterns (`token=`, `secret=`, `password=`, `api_key=`, `authorization:`). Slack messages never include raw prompts, customer data, or secrets. |
| **Guaranteed Cleanup** | `docker_runner.py` executes `docker stop` + `docker rm -f` in a `finally` block regardless of pull errors, health check timeouts, test failures, or mid-run cancellation. |
