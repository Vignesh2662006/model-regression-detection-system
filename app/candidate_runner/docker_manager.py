"""Docker access via the Docker CLI (list-form subprocess, never shell=True).

Why CLI rather than the Docker SDK: zero extra dependencies, the commands are
exactly what a human would type (easy to debug), and trivial to mock in tests.

Security rules enforced by this module:
- Never invokes shell=True.
- Never mounts host filesystem or Docker socket into candidate containers.
- Never passes --privileged.
- Uses per-job temporary DOCKER_CONFIG for private registry authentication so
  credentials never leak across tenants or persist on disk.
- Enforces CPU, memory, PID, capability drop, no-new-privileges, optional read-only
  root filesystem, and isolated Docker networking with ICC disabled.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

from app.core.security import redact_text


class DockerError(RuntimeError):
    pass


class DockerManager:
    def __init__(self, docker_bin: str = "docker", runner: Callable = subprocess.run):
        self.docker_bin = docker_bin
        self._runner = runner

    def _run(
        self,
        args: list[str],
        timeout: int = 60,
        *,
        input_data: str | None = None,
        env: dict[str, str] | None = None,
    ) -> str:
        kwargs: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "timeout": timeout,
            "check": False,
        }
        if input_data is not None:
            kwargs["input"] = input_data
        if env is not None:
            kwargs["env"] = env
        try:
            proc = self._runner([self.docker_bin, *args], **kwargs)
        except FileNotFoundError as exc:
            raise DockerError("Docker CLI not found. Install Docker and make sure it is on PATH.") from exc
        except subprocess.TimeoutExpired as exc:
            raise DockerError(f"'docker {args[0]}' timed out after {timeout}s") from exc
        if proc.returncode != 0:
            detail = redact_text((proc.stderr or proc.stdout or "").strip(), max_length=1000)
            raise DockerError(f"'docker {args[0]}' failed: {detail}")
        return proc.stdout.strip()

    @contextmanager
    def temporary_registry_session(
        self,
        registry_host: str | None,
        username: str | None,
        secret: str | None,
    ) -> Iterator[dict[str, str] | None]:
        """Authenticate using an ephemeral DOCKER_CONFIG directory (cleaned up on exit)."""
        if not (registry_host and username and secret):
            yield None
            return

        with tempfile.TemporaryDirectory(prefix="mrds-docker-cfg-") as cfg_dir:
            env = {**os.environ, "DOCKER_CONFIG": cfg_dir}
            self._run(
                ["login", registry_host, "-u", username, "--password-stdin"],
                timeout=60,
                input_data=secret,
                env=env,
            )
            try:
                yield env
            finally:
                try:
                    self._run(["logout", registry_host], timeout=15, env=env)
                except DockerError:
                    pass

    def build_image(self, build_context: str | Path, tag: str, timeout: int = 600) -> None:
        context = Path(build_context)
        if not (context / "Dockerfile").is_file():
            raise DockerError(f"No Dockerfile found in build context: {context}")
        self._run(["build", "-t", tag, str(context)], timeout=timeout)

    def pull_image(
        self,
        image_ref: str,
        *,
        timeout: int = 300,
        env: dict[str, str] | None = None,
    ) -> None:
        if not image_ref or image_ref.startswith("-"):
            raise DockerError(f"Invalid image reference: {image_ref!r}")
        self._run(["pull", image_ref], timeout=timeout, env=env)

    def resolve_digest(self, image_ref: str, *, env: dict[str, str] | None = None) -> str | None:
        """Extract the immutable sha256 digest from RepoDigests of a pulled local image."""
        out = self._run(
            ["image", "inspect", "--format", "{{json .RepoDigests}}", image_ref],
            timeout=30,
            env=env,
        )
        try:
            digests = json.loads(out)
        except ValueError:
            return None
        if not isinstance(digests, list):
            return None
        for entry in digests:
            if isinstance(entry, str) and "@sha256:" in entry:
                return "sha256:" + entry.split("@sha256:", 1)[1].strip().lower()
        return None

    def verify_digest(self, image_ref: str, expected_digest: str, *, env: dict[str, str] | None = None) -> bool:
        expected = expected_digest.strip().lower()
        if not expected.startswith("sha256:"):
            raise DockerError(f"Expected digest must start with sha256:, got {expected_digest!r}")
        actual = self.resolve_digest(image_ref, env=env)
        if actual is None:
            # If the image was pulled directly by digest (`repo@sha256:...`), verify ID/RepoDigests
            if f"@{expected}" in image_ref.lower():
                return True
            raise DockerError(f"Could not verify digest for image {image_ref}")
        if actual != expected:
            raise DockerError(f"Image digest mismatch: expected {expected}, got {actual}")
        return True

    def inspect_image_metadata(self, image_ref: str, *, env: dict[str, str] | None = None) -> dict[str, Any]:
        out = self._run(["image", "inspect", image_ref], timeout=30, env=env)
        try:
            items = json.loads(out)
            if isinstance(items, list) and items:
                img = items[0]
                cfg = img.get("Config") or {}
                return {
                    "id": img.get("Id"),
                    "repo_digests": img.get("RepoDigests") or [],
                    "repo_tags": img.get("RepoTags") or [],
                    "user": cfg.get("User") or "",
                    "architecture": img.get("Architecture"),
                    "os": img.get("Os"),
                    "size_bytes": img.get("Size"),
                }
        except ValueError:
            pass
        return {}

    def ensure_isolated_network(self, network_name: str) -> None:
        """Create a dedicated bridge network with inter-container communication disabled."""
        if not network_name or network_name.startswith("-"):
            raise DockerError(f"Invalid network name: {network_name!r}")
        try:
            self._run(["network", "inspect", network_name], timeout=15)
            return
        except DockerError:
            pass
        self._run(
            [
                "network", "create",
                "--driver", "bridge",
                "-o", "com.docker.network.bridge.enable_icc=false",
                network_name,
            ],
            timeout=30,
        )

    def create_per_job_network(self, network_name: str, *, evaluation_id: str) -> None:
        """Create a dedicated single-evaluation bridge network (labeled for cleanup)."""
        if not network_name or network_name.startswith("-"):
            raise DockerError(f"Invalid network name: {network_name!r}")
        self._run(
            [
                "network", "create",
                "--driver", "bridge",
                "--label", "mrds.managed=true",
                "--label", f"mrds.evaluation_id={evaluation_id}",
                network_name,
            ],
            timeout=30,
        )

    def connect_container_to_network(self, network_name: str, container_ref: str) -> None:
        self._run(["network", "connect", network_name, container_ref], timeout=15)

    def disconnect_container_from_network(self, network_name: str, container_ref: str) -> None:
        try:
            self._run(["network", "disconnect", "-f", network_name, container_ref], timeout=15)
        except DockerError:
            pass

    def remove_network(self, network_name: str) -> None:
        try:
            self._run(["network", "rm", network_name], timeout=15)
        except DockerError:
            pass

    def list_managed_containers(self) -> list[dict[str, str]]:
        """List all containers labeled `mrds.managed=true` along with their evaluation ID."""
        out = self._run(
            [
                "ps", "-a",
                "--filter", "label=mrds.managed=true",
                "--format", "{{.ID}}\t{{.Label \"mrds.evaluation_id\"}}\t{{.State}}",
            ],
            timeout=30,
        )
        items: list[dict[str, str]] = []
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 3:
                items.append({"id": parts[0].strip(), "evaluation_id": parts[1].strip(), "state": parts[2].strip()})
        return items

    def remove_orphan_containers(self, active_evaluation_ids: set[str]) -> list[str]:
        """Remove MRDS-managed containers whose evaluation is NOT active. Never touches active jobs."""
        removed: list[str] = []
        for item in self.list_managed_containers():
            eid = item["evaluation_id"]
            if eid and eid in active_evaluation_ids:
                continue
            self.cleanup(item["id"])
            removed.append(item["id"])
        return removed

    def start_container(self, image: str, container_port: int = 8000, name: str | None = None) -> str:
        """Start detached. Host port is chosen by Docker (ephemeral), bound to localhost only."""
        name = name or f"candidate-{uuid.uuid4().hex[:8]}"
        return self._run([
            "run", "-d", "--name", name,
            "-p", f"127.0.0.1::{container_port}",   # empty host port => Docker picks a free one
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--memory", "512m", "--pids-limit", "256",
            image,
        ])

    def start_isolated_container(
        self,
        image: str,
        *,
        container_port: int = 8000,
        name: str | None = None,
        cpus: str = "1.0",
        memory: str = "512m",
        pids_limit: int = 256,
        read_only_rootfs: bool = True,
        network: str | None = None,
        user: str | None = None,
        extra_env: dict[str, str] | None = None,
        labels: dict[str, str] | None = None,
    ) -> str:
        """Start an untrusted customer container with strict runtime hardening."""
        if not image or image.startswith("-"):
            raise DockerError(f"Invalid image reference: {image!r}")
        name = name or f"mrds-eval-{uuid.uuid4().hex[:10]}"
        cmd: list[str] = [
            "run", "-d", "--name", name,
            "-p", f"127.0.0.1::{container_port}",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--cpus", str(cpus),
            "--memory", str(memory),
            "--memory-swap", str(memory),
            "--pids-limit", str(pids_limit),
        ]
        if read_only_rootfs:
            cmd += ["--read-only", "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m"]
        if network:
            cmd += ["--network", network]
        if user:
            cmd += ["--user", user]
        if labels:
            for k, v in labels.items():
                cmd += ["--label", f"{k}={v}"]
        if extra_env:
            for k, v in extra_env.items():
                cmd += ["-e", f"{k}={v}"]
        cmd.append(image)
        return self._run(cmd, timeout=60)

    def get_host_port(self, container_id: str, container_port: int = 8000) -> int:
        out = self._run(["port", container_id, f"{container_port}/tcp"])
        if not out:
            raise DockerError(f"Container {container_id[:12]} has no published port {container_port}")
        try:
            return int(out.splitlines()[0].rsplit(":", 1)[1])
        except (IndexError, ValueError) as exc:
            raise DockerError(f"Could not parse docker port output: {out!r}") from exc

    def is_running(self, container_id: str) -> bool:
        try:
            return self._run(["inspect", "-f", "{{.State.Running}}", container_id]) == "true"
        except DockerError:
            return False

    def get_logs(self, container_id: str, tail: int = 50, max_chars: int = 4000) -> str:
        try:
            raw = self._run(["logs", "--tail", str(tail), container_id])
            return redact_text(raw, max_length=max_chars)
        except DockerError as exc:
            return f"<could not read logs: {exc}>"

    def stop(self, container_id: str) -> None:
        self._run(["stop", "-t", "5", container_id], timeout=30)

    def remove(self, container_id: str) -> None:
        self._run(["rm", "-f", container_id], timeout=30)

    def remove_image(self, image_ref: str) -> None:
        self._run(["rmi", "-f", image_ref], timeout=60)

    def cleanup(self, container_id: str) -> None:
        """Best-effort stop + remove; never raises, so it is safe in `finally`."""
        for step in (self.stop, self.remove):
            try:
                step(container_id)
            except DockerError:
                pass
