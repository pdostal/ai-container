from __future__ import annotations

import os
from pathlib import Path

import pytest
from pytest_subprocess import FakeProcess

from ai_container import engine
from ai_container.models import Engine


def test_explicit_runtime_wins(fake_engine_path) -> None:  # type: ignore[no-untyped-def]
    result = engine.resolve_engine(
        explicit="container", env_runtime="podman", host_platform="Linux"
    )
    assert result is Engine.CONTAINER


def test_env_runtime_used_when_no_explicit(fake_engine_path) -> None:  # type: ignore[no-untyped-def]
    result = engine.resolve_engine(explicit=None, env_runtime="container", host_platform="Linux")
    assert result is Engine.CONTAINER


def test_unknown_runtime_raises() -> None:
    with pytest.raises(engine.UnknownEngineError):
        engine.resolve_engine(explicit="nonsense", env_runtime=None, host_platform="Linux")


def test_autodetects_podman_when_present(fake_engine_path) -> None:  # type: ignore[no-untyped-def]
    result = engine.resolve_engine(explicit=None, env_runtime=None, host_platform="Linux")
    assert result is Engine.PODMAN


def test_falls_back_to_container_on_macos_without_podman(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "container"
    exe.write_text("#!/bin/sh\nexit 0\n")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    result = engine.resolve_engine(explicit=None, env_runtime=None, host_platform="Darwin")
    assert result is Engine.CONTAINER


def test_defaults_to_podman_when_nothing_found(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("PATH", str(tmp_path))
    result = engine.resolve_engine(explicit=None, env_runtime=None, host_platform="Linux")
    assert result is Engine.PODMAN


def test_ensure_available_raises_when_missing(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(engine.EngineNotFoundError):
        engine.ensure_available(Engine.PODMAN)


def test_ensure_available_ok_when_present(fake_engine_path) -> None:  # type: ignore[no-untyped-def]
    engine.ensure_available(Engine.PODMAN)


def test_pull_if_missing_skips_present_image(fp, reporter) -> None:  # type: ignore[no-untyped-def]
    fp.register(["podman", "image", "inspect", "img"], returncode=0)
    engine.pull_if_missing(Engine.PODMAN, "img", reporter=reporter)
    assert ["podman", "pull", "img"] not in fp.calls


def test_pull_if_missing_pulls_absent_image(fp, reporter) -> None:  # type: ignore[no-untyped-def]
    fp.register(["podman", "image", "inspect", "img"], returncode=1)
    fp.register(["podman", "pull", "img"], returncode=0)
    engine.pull_if_missing(Engine.PODMAN, "img", reporter=reporter)
    assert ["podman", "pull", "img"] in fp.calls


def test_pull_if_missing_raises_on_failed_pull(fp, reporter) -> None:  # type: ignore[no-untyped-def]
    fp.register(["podman", "image", "inspect", "img"], returncode=1)
    fp.register(["podman", "pull", "img"], returncode=1)
    with pytest.raises(engine.ImagePullError, match="img"):
        engine.pull_if_missing(Engine.PODMAN, "img", reporter=reporter)


def test_identity_args_podman() -> None:
    args = engine.identity_args(Engine.PODMAN)
    assert args == ["-h", "ai", "--security-opt", "label=disable"]


def test_identity_args_container(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(os, "getuid", lambda: 1000)
    monkeypatch.setattr(os, "getgid", lambda: 1000)
    assert engine.identity_args(Engine.CONTAINER) == ["--uid", "1000", "--gid", "1000"]


def test_network_args_only_for_podman() -> None:
    assert engine.network_args(Engine.PODMAN) == ["--network=pasta", "--userns=keep-id"]
    assert engine.network_args(Engine.CONTAINER) == []


def test_network_args_extra_appended_after_defaults() -> None:
    assert engine.network_args(Engine.PODMAN, ["--dns=1.1.1.1"]) == [
        "--network=pasta",
        "--userns=keep-id",
        "--dns=1.1.1.1",
    ]
    assert engine.network_args(Engine.DOCKER, ["--dns=1.1.1.1"]) == ["--dns=1.1.1.1"]


@pytest.mark.parametrize("flag", ["--network=pasta:-i,dummy0", "--net=host"])
def test_network_args_extra_network_replaces_pasta(flag: str) -> None:
    assert engine.network_args(Engine.PODMAN, [flag]) == ["--userns=keep-id", flag]


def test_tty_args_differ_per_engine() -> None:
    assert engine.tty_args(Engine.PODMAN) == ["-it"]
    assert engine.tty_args(Engine.CONTAINER) == ["-i", "-t"]


def test_debug_args_differ_per_engine() -> None:
    assert engine.debug_args(Engine.PODMAN) == ["--log-level=debug"]
    assert engine.debug_args(Engine.CONTAINER) == ["--debug"]


def test_oci_runtime_args_podman_microvm() -> None:
    assert engine.oci_runtime_args(Engine.PODMAN, microvm=True) == [
        "--runtime",
        "krun",
        "--annotation",
        "krun.use_passt=1",
    ]


@pytest.mark.parametrize(
    ("selected", "microvm"),
    [(Engine.PODMAN, False), (Engine.CONTAINER, True), (Engine.CONTAINER, False)],
)
def test_oci_runtime_args_empty_otherwise(selected: Engine, microvm: bool) -> None:
    assert engine.oci_runtime_args(selected, microvm=microvm) == []


def test_explicit_docker_runtime(fake_engine_path) -> None:  # type: ignore[no-untyped-def]
    result = engine.resolve_engine(explicit="docker", env_runtime=None, host_platform="Linux")
    assert result is Engine.DOCKER


def _only_on_path(tmp_path, monkeypatch, *names: str) -> None:  # type: ignore[no-untyped-def]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in names:
        exe = bin_dir / name
        exe.write_text("#!/bin/sh\nexit 0\n")
        exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))


@pytest.mark.parametrize("host_platform", ["Linux", "Darwin"])
def test_autodetects_docker_last(tmp_path, monkeypatch, host_platform: str) -> None:  # type: ignore[no-untyped-def]
    _only_on_path(tmp_path, monkeypatch, "docker")
    result = engine.resolve_engine(explicit=None, env_runtime=None, host_platform=host_platform)
    assert result is Engine.DOCKER


def test_container_beats_docker_on_macos(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    _only_on_path(tmp_path, monkeypatch, "docker", "container")
    result = engine.resolve_engine(explicit=None, env_runtime=None, host_platform="Darwin")
    assert result is Engine.CONTAINER


def test_identity_args_docker_rootful(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(os, "getuid", lambda: 1234)
    monkeypatch.setattr(os, "getgid", lambda: 5678)
    assert engine.identity_args(Engine.DOCKER) == [
        "-h",
        "ai",
        "--security-opt",
        "label=disable",
        "--user",
        "1234:5678",
    ]


def test_identity_args_docker_rootless_runs_as_mapped_root() -> None:
    assert engine.identity_args(Engine.DOCKER, docker_rootless=True)[-2:] == ["--user", "0:0"]


def test_docker_engine_has_no_podman_only_args() -> None:
    assert engine.network_args(Engine.DOCKER) == []
    assert engine.oci_runtime_args(Engine.DOCKER, microvm=True) == []
    assert engine.tty_args(Engine.DOCKER) == ["-it"]
    assert engine.debug_args(Engine.DOCKER) == ["--debug"]


_INFO = ["docker", "info", "--format", "{{json .SecurityOptions}}"]


def test_docker_is_rootless_true(fp: FakeProcess) -> None:
    fp.register(_INFO, stdout='["name=seccomp,profile=builtin","name=rootless"]')
    assert engine.docker_is_rootless() is True


def test_docker_is_rootless_false(fp: FakeProcess) -> None:
    fp.register(_INFO, stdout='["name=seccomp,profile=builtin","name=cgroupns"]')
    assert engine.docker_is_rootless() is False


def test_docker_is_rootless_daemon_error(fp: FakeProcess) -> None:
    fp.register(_INFO, returncode=1, stderr="Cannot connect to the Docker daemon")
    with pytest.raises(engine.EngineProbeError, match="Cannot connect"):
        engine.docker_is_rootless()


def _ps(cwd: Path) -> list[str]:
    label = f"label={engine.WORKDIR_LABEL}={cwd}"
    return ["podman", "ps", "--filter", label, "--format", "{{.Names}}"]


def test_find_running_returns_newest(fp: FakeProcess, tmp_path: Path) -> None:
    fp.register(_ps(tmp_path), stdout="ai-new\nai-old\n")
    assert engine.find_running(Engine.PODMAN, tmp_path) == "ai-new"


def test_find_running_none(fp: FakeProcess, tmp_path: Path) -> None:
    fp.register(_ps(tmp_path), stdout="")
    assert engine.find_running(Engine.PODMAN, tmp_path) is None


def test_find_running_none_on_engine_error(fp: FakeProcess, tmp_path: Path) -> None:
    fp.register(_ps(tmp_path), returncode=1, stdout="junk")
    assert engine.find_running(Engine.PODMAN, tmp_path) is None


def test_find_running_unsupported_on_container(tmp_path: Path) -> None:
    assert engine.find_running(Engine.CONTAINER, tmp_path) is None


def test_find_all_running_returns_every_name(fp: FakeProcess, tmp_path: Path) -> None:
    fp.register(_ps(tmp_path), stdout="ai-new\nai-old\n")
    assert engine.find_all_running(Engine.PODMAN, tmp_path) == ["ai-new", "ai-old"]


def test_find_all_running_unsupported_on_container(tmp_path: Path) -> None:
    assert engine.find_all_running(Engine.CONTAINER, tmp_path) == []


@pytest.mark.parametrize("output", ["", "invalid", "0.0.0.0:not-a-port\n"])
def test_published_port_rejects_invalid_output(fp: FakeProcess, output: str) -> None:
    fp.register(["podman", "port", "ai-server", "4996/tcp"], stdout=output)
    with pytest.raises(engine.EngineProbeError, match="published port"):
        engine.published_port(Engine.PODMAN, "ai-server", 4996)


def test_published_port_rejects_engine_failure(fp: FakeProcess) -> None:
    fp.register(["podman", "port", "ai-server", "4996/tcp"], stdout="0.0.0.0:5123\n", returncode=1)
    with pytest.raises(engine.EngineProbeError, match="published port"):
        engine.published_port(Engine.PODMAN, "ai-server", 4996)


def _list_ps() -> list[str]:
    return [
        "podman",
        "ps",
        "--filter",
        f"label={engine.WORKDIR_LABEL}",
        "--format",
        engine._PS_FORMAT,
    ]


def test_list_running_parses_containers(fp: FakeProcess) -> None:
    fp.register(_list_ps(), stdout="ai-b\t/home/a\ttrue\nai-a\t/home/z\tfalse\n")
    fp.register(
        ["podman", "inspect", "--format", engine._INSPECT_FORMAT, "ai-b", "ai-a"],
        stdout=(
            '/ai-b\t["/usr/local/bin/opencode-launch"]\t["--continue"]'
            '\t["OPENCODE_PASSWORD=secret"]\n'
            '/ai-a\t["/bin/bash"]\tnull\t["HOME=/home/coder"]\n'
        ),
    )
    fp.register(["podman", "port", "ai-b", "4996/tcp"], stdout="0.0.0.0:4996\n")
    infos = engine.list_running(Engine.PODMAN)
    assert [(i.name, i.workdir, i.command, i.password, i.port) for i in infos] == [
        ("ai-b", "/home/a", "/usr/local/bin/opencode-launch --continue", "secret", 4996),
        ("ai-a", "/home/z", "/bin/bash", None, None),
    ]


def test_list_running_shows_pi_server_port(fp: FakeProcess) -> None:
    fp.register(_list_ps(), stdout="ai-p\t/home/p\t\ttrue\n")
    fp.register(
        ["podman", "inspect", "--format", engine._INSPECT_FORMAT, "ai-p"],
        stdout='/ai-p\t["/bin/sh"]\t["-c","exec socat ..."]\t["HOME=/home/coder"]\n',
    )
    fp.register(["podman", "port", "ai-p", "4996/tcp"], stdout="0.0.0.0:4996\n")
    infos = engine.list_running(Engine.PODMAN)
    assert [(i.name, i.port, i.password) for i in infos] == [("ai-p", 4996, None)]


def test_container_shell_reads_shell_env(fp: FakeProcess) -> None:
    fp.register(
        ["podman", "inspect", "--format", "{{json .Config.Env}}", "ai-abc"],
        stdout='["HOME=/home/coder","SHELL=/usr/bin/zsh"]\n',
    )
    assert engine.container_shell(Engine.PODMAN, "ai-abc") == "/usr/bin/zsh"


def test_container_shell_absent_is_none(fp: FakeProcess) -> None:
    fp.register(
        ["podman", "inspect", "--format", "{{json .Config.Env}}", "ai-abc"],
        stdout='["HOME=/home/coder"]\n',
    )
    assert engine.container_shell(Engine.PODMAN, "ai-abc") is None


def test_list_running_empty(fp: FakeProcess) -> None:
    fp.register(_list_ps(), stdout="")
    assert engine.list_running(Engine.PODMAN) == []


def test_list_running_engine_error(fp: FakeProcess) -> None:
    fp.register(_list_ps(), returncode=1, stderr="boom")
    with pytest.raises(engine.EngineProbeError, match="boom"):
        engine.list_running(Engine.PODMAN)


def test_list_running_unsupported_on_container() -> None:
    assert engine.list_running(Engine.CONTAINER) == []
