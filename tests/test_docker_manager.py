import subprocess
from types import SimpleNamespace

import pytest

from app.candidate_runner.docker_manager import DockerError, DockerManager


def fake(returncode=0, stdout="", stderr="", calls=None):
    def run(cmd, **kw):
        assert kw.get("shell") is None and isinstance(cmd, list)
        if calls is not None:
            calls.append(cmd)
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)
    return run


def test_build_requires_dockerfile(tmp_path):
    with pytest.raises(DockerError, match="No Dockerfile"):
        DockerManager(runner=fake()).build_image(tmp_path, "x:y")


def test_build_command(tmp_path):
    (tmp_path / "Dockerfile").write_text("FROM scratch")
    calls = []
    DockerManager(runner=fake(calls=calls)).build_image(tmp_path, "x:y")
    assert calls[0][:4] == ["docker", "build", "-t", "x:y"]


def test_start_uses_ephemeral_localhost_port_and_hardening():
    calls = []
    cid = DockerManager(runner=fake(stdout="abc123\n", calls=calls)).start_container("img")
    assert cid == "abc123"
    cmd = calls[0]
    assert "127.0.0.1::8000" in cmd and "--privileged" not in cmd
    assert "--cap-drop" in cmd and "no-new-privileges" in cmd
    assert not any("docker.sock" in c for c in cmd)


def test_get_host_port_parses_ipv4_and_ipv6_lines():
    dm = DockerManager(runner=fake(stdout="127.0.0.1:49153\n[::1]:49153"))
    assert dm.get_host_port("c") == 49153


def test_get_host_port_empty_raises():
    with pytest.raises(DockerError):
        DockerManager(runner=fake(stdout="")).get_host_port("c")


def test_nonzero_exit_raises_with_stderr():
    with pytest.raises(DockerError, match="boom"):
        DockerManager(runner=fake(returncode=1, stderr="boom")).stop("c")


def test_missing_docker_binary():
    def run(*a, **k):
        raise FileNotFoundError
    with pytest.raises(DockerError, match="not found"):
        DockerManager(runner=run).stop("c")


def test_timeout_wrapped():
    def run(*a, **k):
        raise subprocess.TimeoutExpired("docker", 1)
    with pytest.raises(DockerError, match="timed out"):
        DockerManager(runner=run).stop("c")


def test_cleanup_never_raises():
    DockerManager(runner=fake(returncode=1, stderr="x")).cleanup("c")
