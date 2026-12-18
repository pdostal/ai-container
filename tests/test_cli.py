from __future__ import annotations

import os
import socket
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from pytest_subprocess import FakeProcess
from typer.testing import CliRunner

from ai_container import __version__, defaults, git_utils, selinux, terminal
from ai_container import cli as cli_mod
from ai_container import engine as engine_ops

runner = CliRunner()


@pytest.fixture
def captured_run(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Replace the final `podman run ...` invocation with a spy."""
    calls: list[list[str]] = []

    def fake_run(argv: list[str], *, terminal_title: str | None = None) -> int:
        calls.append(argv)
        return 0

    monkeypatch.setattr(cli_mod, "run", fake_run)
    monkeypatch.setattr(cli_mod, "spawn_relay_chmod_fix", lambda *a, **k: None)
    return calls


def test_help_shows_dash_dash_usage() -> None:
    result = runner.invoke(cli_mod.app, ["--help"])
    assert result.exit_code == 0
    assert "tool_args" in result.output


def test_help_output_has_no_box_drawing_borders() -> None:
    result = runner.invoke(cli_mod.app, ["--help"])
    assert result.exit_code == 0
    assert not any(char in result.output for char in "\u256d\u2570\u2502\u2500")


@pytest.mark.parametrize("flag", ["--version", "-v"])
def test_version_prints_and_exits_before_any_engine_work(flag: str) -> None:
    result = runner.invoke(cli_mod.app, [flag])
    assert result.exit_code == 0
    assert "ai-container" in result.output
    assert __version__ in result.output


def test_unknown_runtime_errors(isolated_home: Path, workdir: Path, fake_engine_path: Path) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "nonsense"])
    assert result.exit_code == 1
    assert "Unknown --runtime" in result.output


def test_missing_engine_binary_errors(
    isolated_home: Path, workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(workdir))  # no podman/container anywhere
    result = runner.invoke(cli_mod.app, ["--runtime", "podman"])
    assert result.exit_code == 1
    assert "not found on $PATH" in result.output


def test_refuses_to_run_from_home(
    isolated_home: Path, fake_engine_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(isolated_home)
    result = runner.invoke(cli_mod.app, ["--runtime", "podman"])
    assert result.exit_code == 1
    assert "your entire $HOME" in result.output


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("--claude", "--opencode"),
        ("--claude", "--codex"),
        ("--claude", "--copilot"),
        ("--opencode", "--codex"),
        ("--opencode", "--copilot"),
        ("--codex", "--copilot"),
        ("--claude", "--pi"),
        ("--opencode", "--pi"),
        ("--codex", "--pi"),
        ("--copilot", "--pi"),
    ],
)
def test_assistant_shortcuts_are_mutually_exclusive(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, first: str, second: str
) -> None:
    result = runner.invoke(cli_mod.app, [first, second])
    assert result.exit_code == 1
    assert "Cannot combine assistant shortcuts" in result.output


def test_happy_path_builds_expected_argv(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--", "--resume"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert argv[0] == "podman"
    assert argv[-1] == "--resume"
    assert "--rm" in argv
    assert "--name" in argv
    assert "--network=pasta" in argv
    assert "HOME=/home/coder" in argv


def test_workdir_flag_mounts_that_directory(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    target = isolated_home / "src" / "project"
    target.mkdir(parents=True)
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--workdir", str(target)])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert f"--mount=type=bind,source={target},target=/home/coder/src/project" in argv
    assert argv[argv.index("-w") + 1] == "/home/coder/src/project"
    assert f"{engine_ops.WORKDIR_LABEL}={target}" in argv
    assert f"source={workdir}" not in " ".join(argv)


def test_workdir_flag_rejects_missing_directory(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    missing = workdir / "missing"
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--workdir", str(missing)])
    assert result.exit_code == 1
    assert "Not a directory:" in result.output
    assert "missing" in result.output


def test_microvm_adds_krun_runtime_and_passt_annotation(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--microvm"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert "--runtime" in argv
    assert argv[argv.index("--runtime") + 1] == "krun"
    assert "--annotation" in argv
    assert argv[argv.index("--annotation") + 1] == "krun.use_passt=1"


def _stub_rootless(monkeypatch: pytest.MonkeyPatch, value: bool) -> None:
    monkeypatch.setattr(engine_ops, "docker_is_rootless", lambda: value)


def test_docker_rootful_argv(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_rootless(monkeypatch, False)
    result = runner.invoke(cli_mod.app, ["--runtime", "docker", "--add-host", "a.example:1.2.3.4"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert argv[0] == "docker"
    assert argv[argv.index("--user") + 1] == f"{os.getuid()}:{os.getgid()}"
    assert "--add-host=a.example:1.2.3.4" in argv
    assert "--network=pasta" not in argv
    assert "ai" in argv
    assert not any(arg.endswith(",z") or arg.endswith(":z") for arg in argv)


def test_docker_rootless_runs_as_mapped_root(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_rootless(monkeypatch, True)
    result = runner.invoke(cli_mod.app, ["--runtime", "docker"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert argv[argv.index("--user") + 1] == "0:0"


def test_docker_selinux_uses_label_disable_not_mount_suffix(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_rootless(monkeypatch, False)
    monkeypatch.setattr(selinux, "detect", lambda **_: selinux.SELinuxStatus(enabled=True))
    result = runner.invoke(cli_mod.app, ["--runtime", "docker"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert "label=disable" in argv
    assert not any(",z" in arg or ":z" in arg.lower() for arg in argv)


def test_docker_daemon_probe_failure_errors(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom() -> bool:
        raise engine_ops.EngineProbeError("Cannot connect")

    monkeypatch.setattr(engine_ops, "docker_is_rootless", boom)
    result = runner.invoke(cli_mod.app, ["--runtime", "docker"])
    assert result.exit_code == 1
    assert "Could not query the docker daemon: Cannot connect" in result.output


def test_microvm_rejected_on_docker_engine(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_rootless(monkeypatch, False)
    result = runner.invoke(cli_mod.app, ["--runtime", "docker", "--microvm"])
    assert result.exit_code == 1
    assert "--microvm is only supported with the podman engine" in result.output


def test_microvm_rejected_on_container_engine(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "container", "--microvm"])
    assert result.exit_code == 1
    assert "--microvm is only supported with the podman engine" in result.output


def test_nested_podman_adds_fuse_and_tun_devices(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_mod, "_has_fuse_device", lambda: True)
    monkeypatch.setattr(cli_mod, "_has_net_tun_device", lambda: True)
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--nested-podman"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert [argv[i + 1] for i, arg in enumerate(argv) if arg == "--device"] == [
        "/dev/fuse",
        "/dev/net/tun",
    ]
    security_opts = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--security-opt"]
    assert "unmask=ALL" in security_opts
    assert "seccomp=unconfined" in security_opts


def test_nested_podman_needs_fuse_on_the_host(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_mod, "_has_fuse_device", lambda: False)
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--nested-podman"])
    assert result.exit_code == 1
    assert "--nested-podman needs /dev/fuse on the host" in result.output


def test_nested_podman_needs_net_tun_on_the_host(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_mod, "_has_fuse_device", lambda: True)
    monkeypatch.setattr(cli_mod, "_has_net_tun_device", lambda: False)
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--nested-podman"])
    assert result.exit_code == 1
    assert "--nested-podman needs /dev/net/tun on the host" in result.output


def test_nested_podman_rejected_on_docker_engine(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_rootless(monkeypatch, False)
    monkeypatch.setattr(cli_mod, "_has_fuse_device", lambda: True)
    result = runner.invoke(cli_mod.app, ["--runtime", "docker", "--nested-podman"])
    assert result.exit_code == 1
    assert "--nested-podman is only supported with the podman engine" in result.output


def test_add_host_flag_adds_flag_on_podman(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    result = runner.invoke(
        cli_mod.app, ["--runtime", "podman", "--add-host", "foo.example.com:1.2.3.4"]
    )
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert "--add-host=foo.example.com:1.2.3.4" in argv


def test_add_host_rejected_on_container_engine(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    result = runner.invoke(
        cli_mod.app, ["--runtime", "container", "--add-host", "foo.example.com:1.2.3.4"]
    )
    assert result.exit_code == 1
    assert "--add-host is only supported with the podman engine" in result.output


def test_add_host_rejects_malformed_entry(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--add-host", "no-colon-here"])
    assert result.exit_code == 1
    assert "Invalid --add-host entry" in result.output


def test_add_host_from_config_file_applied_on_podman(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    config_dir = isolated_home / ".config"
    config_dir.mkdir()
    (config_dir / "ai-container.toml").write_text('add_hosts = ["cfg.example.com:9.9.9.9"]\n')
    result = runner.invoke(cli_mod.app, ["--runtime", "podman"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert "--add-host=cfg.example.com:9.9.9.9" in argv


def test_add_host_from_config_file_silently_skipped_on_container(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    config_dir = isolated_home / ".config"
    config_dir.mkdir()
    (config_dir / "ai-container.toml").write_text('add_hosts = ["cfg.example.com:9.9.9.9"]\n')
    result = runner.invoke(cli_mod.app, ["--runtime", "container"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert not any("cfg.example.com" in arg for arg in argv)


def test_add_host_config_and_cli_combine_and_dedupe(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    config_dir = isolated_home / ".config"
    config_dir.mkdir()
    (config_dir / "ai-container.toml").write_text(
        'add_hosts = ["cfg.example.com:9.9.9.9", "shared.example.com:5.5.5.5"]\n'
    )
    result = runner.invoke(
        cli_mod.app,
        [
            "--runtime",
            "podman",
            "--add-host",
            "shared.example.com:5.5.5.5",
            "--add-host",
            "cli.example.com:8.8.8.8",
        ],
    )
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert "--add-host=cfg.example.com:9.9.9.9" in argv
    assert "--add-host=cli.example.com:8.8.8.8" in argv
    assert argv.count("--add-host=shared.example.com:5.5.5.5") == 1


@pytest.mark.parametrize(
    "flags",
    [["--network-arg=--network=pasta:-i,dummy0"], ["--network-arg", "--network=pasta:-i,dummy0"]],
)
def test_network_arg_replaces_default_network(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    flags: list[str],
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", *flags])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert "--network=pasta:-i,dummy0" in argv
    assert "--network=pasta" not in argv
    assert "--userns=keep-id" in argv


def test_network_arg_config_and_cli_combine_and_dedupe(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    config_dir = isolated_home / ".config"
    config_dir.mkdir()
    (config_dir / "ai-container.toml").write_text(
        'extra_network_args = ["--dns=1.1.1.1", "--dns=8.8.8.8"]\n'
    )
    result = runner.invoke(
        cli_mod.app,
        ["--runtime", "podman", "--network-arg=--dns=8.8.8.8", "--network-arg=--dns=9.9.9.9"],
    )
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert "--network=pasta" in argv
    assert argv.count("--dns=8.8.8.8") == 1
    assert "--dns=1.1.1.1" in argv
    assert "--dns=9.9.9.9" in argv


def test_add_host_from_malformed_config_file_errors(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    config_dir = isolated_home / ".config"
    config_dir.mkdir()
    (config_dir / "ai-container.toml").write_text("this is not [valid toml\n")
    result = runner.invoke(cli_mod.app, ["--runtime", "podman"])
    assert result.exit_code == 1
    assert "Failed to parse" in result.output


def test_env_from_config_and_cli_combine_and_dedupe(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_dir = isolated_home / ".config"
    config_dir.mkdir()
    (config_dir / "ai-container.toml").write_text('extra_envs = ["CONFIG_ENV", "SHARED_ENV"]\n')
    monkeypatch.setenv("CONFIG_ENV", "from-config")
    monkeypatch.setenv("SHARED_ENV", "shared")
    monkeypatch.setenv("CLI_ENV", "from-cli")
    result = runner.invoke(
        cli_mod.app,
        ["--runtime", "podman", "--extra-env", "SHARED_ENV", "--extra-env", "CLI_ENV"],
    )
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert "CONFIG_ENV=from-config" in argv
    assert "CLI_ENV=from-cli" in argv
    assert argv.count("SHARED_ENV=shared") == 1


def test_env_skips_unset_host_variable(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MISSING_ENV", raising=False)
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--extra-env", "MISSING_ENV"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert not any(arg.startswith("MISSING_ENV=") for arg in argv)


def test_explicit_workspace_mounts_dirs_and_prints_banner(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    tmp_path: Path,
) -> None:
    ws_dir = tmp_path / "ws-repo"
    ws_dir.mkdir()
    config_dir = isolated_home / ".config"
    config_dir.mkdir()
    (config_dir / "ai-container.toml").write_text(
        f'[[workspace]]\nname = "frontend"\ndirs = ["{ws_dir}"]\n'
    )
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--workspace", "frontend"])
    assert result.exit_code == 0, result.output
    (line,) = [ln for ln in result.output.splitlines() if "Workspace: frontend" in ln]
    assert "podman container: ai-" in line
    (argv,) = captured_run
    assert any(str(ws_dir) in flag for flag in argv)


def test_unknown_workspace_name_errors(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--workspace", "nonexistent"])
    assert result.exit_code == 1
    assert "Unknown workspace" in result.output


def test_auto_workspaces_detects_from_cwd(
    isolated_home: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws_dir = isolated_home.parent / "ws-repo"
    ws_dir.mkdir()
    monkeypatch.chdir(ws_dir)
    config_dir = isolated_home / ".config"
    config_dir.mkdir()
    (config_dir / "ai-container.toml").write_text(
        f'auto_workspaces = true\n[[workspace]]\nname = "frontend"\ndirs = ["{ws_dir}"]\n'
    )
    result = runner.invoke(cli_mod.app, ["--runtime", "podman"])
    assert result.exit_code == 0, result.output
    assert "Workspace: frontend" in result.output


def test_no_workspace_omits_banner_line(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman"])
    assert result.exit_code == 0, result.output
    assert "Workspace:" not in result.output


def test_short_unknown_option_forwarded_without_dash_dash(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "-c"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert argv[-1] == "-c"


def test_long_unknown_option_forwarded_without_dash_dash(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--claude", "--resume"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert argv[-1] == "--resume"
    assert "/usr/local/bin/claude" in argv


def test_own_flag_recognized_regardless_of_position_relative_to_unknown_ones(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "-c", "--entrypoint", "/bin/bash"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert "/bin/bash" in argv
    assert argv[-1] == "-c"


def test_dash_dash_still_forwards_a_colliding_flag_name_literally(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    """`--debug` collides with our own flag, so forwarding it to the
    entrypoint (rather than turning on our debug output) requires `--`.
    """
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--claude", "--", "--debug"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert argv[-1] == "--debug"
    assert "--log-level=debug" not in argv  # our own debug mode was NOT triggered


def test_default_entrypoint_is_opencode(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    assert "/usr/local/bin/opencode-launch" in argv


@pytest.mark.parametrize(
    ("flag", "entrypoint"),
    [
        ("--claude", "/usr/local/bin/claude"),
        ("--opencode", "/usr/local/bin/opencode-launch"),
        ("--codex", "/usr/bin/codex"),
        ("--copilot", "/usr/local/bin/copilot"),
        ("--pi", "/usr/bin/pi"),
    ],
)
def test_assistant_flag_switches_entrypoint(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    flag: str,
    entrypoint: str,
) -> None:
    runner.invoke(cli_mod.app, ["--runtime", "podman", flag])
    (argv,) = captured_run
    assert entrypoint in argv


@pytest.mark.parametrize(
    ("name", "entrypoint"),
    [
        ("opencode", "/usr/local/bin/opencode-launch"),
        ("claude", "/usr/local/bin/claude"),
        ("codex", "/usr/bin/codex"),
        ("copilot", "/usr/local/bin/copilot"),
        ("pi", "/usr/bin/pi"),
    ],
)
def test_assistant_subcommand_matches_shortcut(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    name: str,
    entrypoint: str,
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", name])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert entrypoint in argv


def test_assistant_subcommand_forwards_its_arguments(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    runner.invoke(cli_mod.app, ["--runtime", "podman", "pi", "--resume"])
    (argv,) = captured_run
    assert "/usr/bin/pi" in argv
    assert argv[-1] == "--resume"


def test_double_dash_keeps_assistant_name_literal(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    runner.invoke(cli_mod.app, ["--runtime", "podman", "--", "pi"])
    (argv,) = captured_run
    assert "/usr/local/bin/opencode-launch" in argv
    assert argv[-1] == "pi"


def test_double_dash_after_assistant_subcommand_still_forwards_literal(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    runner.invoke(cli_mod.app, ["--runtime", "podman", "claude", "--", "--debug"])
    (argv,) = captured_run
    assert "/usr/local/bin/claude" in argv
    assert argv[-1] == "--debug"


def test_double_dash_keeps_subcommand_name_literal(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    """A subcommand name after `--` is tool input, not a launcher subcommand."""
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "pi", "--", "help"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert "/usr/bin/pi" in argv
    assert argv[-1] == "help"
    assert "Usage:" not in result.output


def test_double_dash_keeps_subcommand_name_literal_without_assistant(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--", "help"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert "/usr/local/bin/opencode-launch" in argv
    assert argv[-1] == "help"
    assert "Usage:" not in result.output


def test_running_line_shows_entrypoint_and_args(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "pi", "--", "--help"])
    assert result.exit_code == 0, result.output
    assert "Running pi --help" in result.output
    assert "Passing params:" not in result.output


def test_running_line_always_names_bundled_entrypoint(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "pi"])
    assert result.exit_code == 0, result.output
    assert "Running pi" in result.output
    assert "Using entrypoint:" not in result.output


def test_explicit_assistant_flag_wins_over_subcommand_name(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    runner.invoke(cli_mod.app, ["--runtime", "podman", "--claude", "pi"])
    (argv,) = captured_run
    assert "/usr/local/bin/claude" in argv
    assert argv[-1] == "pi"


def test_codex_shortcut_disables_daemon_auto_start(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--codex", "--resume"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert "/usr/bin/codex" in argv
    assert argv[-3:] == ["--disable", "daemon_auto_start", "--resume"]


def test_explicit_entrypoint_wins_over_claude(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    runner.invoke(cli_mod.app, ["--runtime", "podman", "--claude", "--entrypoint", "/bin/bash"])
    (argv,) = captured_run
    assert "/bin/bash" in argv
    assert "/usr/local/bin/claude" not in argv


def test_init_creates_and_mounts_host_assistant_state(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--init"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert argv[argv.index("--entrypoint") + 1] == "/usr/local/bin/init.sh"
    for rel in defaults.ASSISTANT_DIRECTORY_MOUNTS:
        assert (isolated_home / rel).is_dir()
        assert f"{isolated_home}/{rel}:/home/coder/{rel}" in argv
    assert (isolated_home / ".claude.json").is_file()
    assert f"{isolated_home}/.claude.json:/home/coder/.claude.json" in argv
    assert "Created directory" in result.output
    assert "Created file" in result.output


def test_init_preserves_and_skips_existing_paths(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    agents = isolated_home / ".agents"
    agents.write_text("keep")
    claude_json = isolated_home / ".claude.json"
    claude_json.write_text("keep")
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--init"])
    assert result.exit_code == 0, result.output
    assert agents.read_text() == "keep"
    assert claude_json.read_text() == "keep"
    assert "Already exists, skipping" in result.output


@pytest.mark.parametrize(
    "flag", ["--claude", "--opencode", "--codex", "--copilot", "--pi", "--shell", "--server"]
)
def test_init_conflicts_with_other_launch_modes(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, flag: str
) -> None:
    result = runner.invoke(cli_mod.app, ["--init", flag])
    assert result.exit_code == 1
    assert "--init cannot be combined" in result.output


def test_init_conflicts_with_explicit_entrypoint(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    result = runner.invoke(cli_mod.app, ["--init", "--entrypoint", "/bin/true"])
    assert result.exit_code == 1
    assert "--init cannot be combined" in result.output


@pytest.mark.parametrize("flag", ["--claude", "--codex", "--copilot"])
def test_server_conflicts_with_non_opencode_shortcuts(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, flag: str
) -> None:
    result = runner.invoke(cli_mod.app, ["--server", flag])
    assert result.exit_code == 1
    assert "--server supports only the bundled OpenCode or pi entrypoint" in result.output


def test_server_conflicts_with_explicit_entrypoint(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    result = runner.invoke(cli_mod.app, ["--server", "--entrypoint", "/bin/true"])
    assert result.exit_code == 1
    assert "--server supports only the bundled OpenCode or pi entrypoint" in result.output


def test_no_tool_mounts_or_envs_without_config(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (isolated_home / ".config/gh").mkdir(parents=True)
    monkeypatch.setenv("BUGZILLA_API_KEY", "bz")
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    assert not any("/.config/gh" in a for a in argv)
    assert not any(a.startswith("BUGZILLA_API_KEY=") for a in argv)
    assert any(a.startswith("OPENCODE_PASSWORD=") for a in argv)


def test_container_gets_private_xdg_state_home(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    name = argv[argv.index("--name") + 1]
    assert f"XDG_STATE_HOME=/home/coder/.local/state/ai-container/{name}" in argv


def _make_assistant_paths(home: Path) -> None:
    for d in (
        ".agents",
        ".claude",
        ".codex",
        ".copilot",
        ".config/opencode",
        ".local/share/opencode",
        ".pi/agent",
        ".pi-lens",
    ):
        (home / d).mkdir(parents=True)
    (home / ".claude.json").write_text("{}")


def test_assistant_mounts_are_automatic_and_read_write(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    _make_assistant_paths(isolated_home)
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    for rel in (
        ".agents",
        ".claude",
        ".claude.json",
        ".codex",
        ".copilot",
        ".config/opencode",
        ".local/share/opencode",
        ".cache",
        ".pi/agent",
        ".pi-lens",
    ):
        assert f"{isolated_home}/{rel}:/home/coder/{rel}" in argv


def test_pi_transpile_cache_mounts_are_created_on_launch(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    """A plain launch must create and mount jiti's cache, without needing --init.

    A missing host directory silently drops the mount, and pi then re-transpiles
    every extension on every start (~57s instead of ~4s).
    """
    _make_assistant_paths(isolated_home)
    for rel in defaults.PI_CACHE_MOUNTS:
        assert not (isolated_home / rel).exists()
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    for rel in defaults.PI_CACHE_MOUNTS:
        assert (isolated_home / rel).is_dir()
    assert f"{isolated_home}/.cache:/home/coder/.cache" in argv


def test_assistant_mounts_can_be_disabled_and_config_overrides(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    _make_assistant_paths(isolated_home)
    _write_config(
        isolated_home,
        'disable_mounts = ["~/.config"]\nextra_mounts = ["~/.claude:ro"]\n',
    )
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    assert f"{isolated_home}/.claude:/home/coder/.claude:ro" in argv
    assert f"{isolated_home}/.claude.json:/home/coder/.claude.json" in argv
    assert not _mount_flags_targeting(argv, "/home/coder/.config/opencode")


_VERTEX_VARS = (
    "VERTEX_LOCATION",
    "GCLOUD_PROJECT",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "CLAUDE_CODE_USE_VERTEX",
    "CLOUD_ML_REGION",
)


@pytest.fixture
def clean_vertex_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _VERTEX_VARS:
        monkeypatch.delenv(name, raising=False)


def test_vertex_defaults_are_gated_by_vertex_location(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    clean_vertex_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GCLOUD_PROJECT", "proj")
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    assert {"ANTHROPIC_VERTEX_PROJECT_ID=proj", "GOOGLE_CLOUD_PROJECT=proj"} <= set(argv)
    assert not any(a.startswith(("CLAUDE_CODE_USE_VERTEX=", "CLOUD_ML_REGION=")) for a in argv)
    assert not any(a.startswith("VERTEX_LOCATION=") for a in argv)
    captured_run.clear()
    monkeypatch.setenv("VERTEX_LOCATION", "global")
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    assert {"CLAUDE_CODE_USE_VERTEX=1", "CLOUD_ML_REGION=global", "VERTEX_LOCATION=global"} <= set(
        argv
    )


def test_vertex_project_vars_skipped_without_gcloud_project(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    clean_vertex_env: None,
) -> None:
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    assert not any(
        a.startswith(("ANTHROPIC_VERTEX_PROJECT_ID=", "GOOGLE_CLOUD_PROJECT=")) for a in argv
    )


def test_vertex_credentials_file_mounted_read_only(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    clean_vertex_env: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    creds = tmp_path / "sa.json"
    creds.write_text("{}")
    target = "/home/coder/.config/gcloud/application_default_credentials.json"
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(creds))
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    assert f"{creds}:{target}:ro" in argv
    assert f"GOOGLE_APPLICATION_CREDENTIALS={target}" in argv


def test_vertex_credentials_missing_file_skipped(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    clean_vertex_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/does/not/exist.json")
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    assert not any(a.startswith("GOOGLE_APPLICATION_CREDENTIALS=") for a in argv)
    assert not any("exist.json" in a for a in argv)


def test_disable_mount_removes_credentials_mount_and_env(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    clean_vertex_env: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    creds = tmp_path / "sa.json"
    creds.write_text("{}")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(creds))
    runner.invoke(cli_mod.app, ["--runtime", "podman", "--disable-mount", str(tmp_path)])
    (argv,) = captured_run
    assert not any("application_default_credentials" in a for a in argv)
    assert not any(a.startswith("GOOGLE_APPLICATION_CREDENTIALS=") for a in argv)


def test_disable_env_and_config_override_vertex_defaults(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    clean_vertex_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VERTEX_LOCATION", "global")
    monkeypatch.setenv("GCLOUD_PROJECT", "proj")
    _write_config(isolated_home, 'extra_envs = ["CLOUD_ML_REGION=eu"]\n')
    runner.invoke(cli_mod.app, ["--runtime", "podman", "--disable-env", "CLAUDE_CODE_USE_VERTEX"])
    (argv,) = captured_run
    assert "CLOUD_ML_REGION=eu" in argv
    assert "CLOUD_ML_REGION=global" not in argv
    assert not any(a.startswith("CLAUDE_CODE_USE_VERTEX=") for a in argv)


def test_config_mounts_dirs_files_access_and_explicit_target(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    (isolated_home / ".claude").mkdir()
    (isolated_home / ".claude.json").write_text("{}")
    (isolated_home / ".config/gh").mkdir(parents=True)
    (isolated_home / "src").mkdir()
    _write_config(
        isolated_home,
        'extra_mounts = ["~/.claude", "~/.claude.json", "~/.config/gh:ro", "~/src:/opt/src:ro"]\n',
    )
    result = runner.invoke(cli_mod.app, ["--runtime", "podman"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert f"{isolated_home}/.claude:/home/coder/.claude" in argv
    assert f"{isolated_home}/.claude.json:/home/coder/.claude.json" in argv
    assert f"{isolated_home}/.config/gh:/home/coder/.config/gh:ro" in argv
    assert f"{isolated_home}/src:/opt/src:ro" in argv


def test_ro_mount_uses_private_selinux_label(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(selinux, "detect", lambda **_kw: selinux.SELinuxStatus(enabled=True))
    (isolated_home / "a").mkdir()
    (isolated_home / "b").mkdir()
    _write_config(isolated_home, 'extra_mounts = ["~/a:ro", "~/b"]\n')
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    assert f"{isolated_home}/a:/home/coder/a:Z,ro" in argv
    assert f"{isolated_home}/b:/home/coder/b:z" in argv


def test_invalid_extra_mount_flag_errors(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--extra-mount", "a:rel"])
    assert result.exit_code == 1
    assert "invalid mount" in result.output


def test_known_hosts_mounted_read_only_and_disableable(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    (isolated_home / ".ssh").mkdir()
    (isolated_home / ".ssh/known_hosts").write_text("")
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    assert f"{isolated_home}/.ssh/known_hosts:/home/coder/.ssh/known_hosts:ro" in argv
    captured_run.clear()
    runner.invoke(
        cli_mod.app, ["--runtime", "podman", "--disable-mount", str(isolated_home / ".ssh")]
    )
    (argv,) = captured_run
    assert not _mount_flags_targeting(argv, "/home/coder/.ssh/known_hosts")


def test_missing_credential_directory_is_not_mounted(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    assert not any("/.claude" in flag for flag in argv)


def test_mount_extra_is_deduplicated(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    tmp_path: Path,
) -> None:
    extra = tmp_path / "extra"
    extra.mkdir()
    runner.invoke(
        cli_mod.app,
        ["--runtime", "podman", "--extra-mount", str(extra), "--extra-mount", str(extra)],
    )
    (argv,) = captured_run
    mount_flags = [flag for flag in argv if str(extra) in flag]
    assert len(mount_flags) == 1


def test_mount_extra_short_flag(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    tmp_path: Path,
) -> None:
    extra = tmp_path / "extra"
    extra.mkdir()
    runner.invoke(cli_mod.app, ["--runtime", "podman", "-m", str(extra)])
    (argv,) = captured_run
    assert any(str(extra) in flag for flag in argv)


def _mount_flags_targeting(argv: list[str], target: str) -> list[str]:
    """Flags that actually declare a mount to ``target`` (``-v ...`` or ``--mount=...``),
    as opposed to e.g. an unrelated ``-w <target>`` argument."""
    return [
        flag
        for flag in argv
        if f"target={target}" in flag or (len(parts := flag.split(":")) > 1 and parts[1] == target)
    ]


def test_config_mount_skipped_when_workdir_target_collides(
    isolated_home: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bin_dir = isolated_home / "bin"
    bin_dir.mkdir()
    _write_config(isolated_home, 'extra_mounts = ["~/bin:ro"]\n')
    monkeypatch.chdir(bin_dir)
    result = runner.invoke(cli_mod.app, ["--runtime", "podman"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    bin_flags = _mount_flags_targeting(argv, "/home/coder/bin")
    assert len(bin_flags) == 1
    assert "type=bind" in bin_flags[0]  # the rw workdir mount, not the ro config mount


def test_cli_mount_wins_over_config_mount_for_same_target(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
) -> None:
    bin_dir = isolated_home / "bin"
    bin_dir.mkdir()
    _write_config(isolated_home, 'extra_mounts = ["~/bin:ro"]\n')
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--extra-mount", str(bin_dir)])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert _mount_flags_targeting(argv, "/home/coder/bin") == [f"{bin_dir}:/home/coder/bin"]


def test_server_mode_sets_detach_and_port(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(terminal, "should_allocate_tty", lambda **_kwargs: True)
    result = runner.invoke(
        cli_mod.app, ["--runtime", "podman", "--server", "--server-port", "5050"]
    )
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert "-d" in argv
    assert "0.0.0.0:5050:4996" in argv
    assert "--rm" in argv
    assert "serve" in argv
    assert "--hostname" in argv
    assert any(a.startswith("OPENCODE_PASSWORD=") for a in argv)
    assert not any(a.startswith("OPENCODE_SERVER_USERNAME=") for a in argv)
    assert "-it" not in argv
    assert not any("/run/host-terminfo" in arg for arg in argv)


@pytest.mark.parametrize("flag", ["--web", "--web-port", "--web-username", "--web-password"])
def test_removed_web_flags_fail_explicitly(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, flag: str
) -> None:
    for argument in (flag, f"{flag}=obsolete"):
        result = runner.invoke(cli_mod.app, [argument])
        assert result.exit_code == 1
        assert f"{flag} was removed" in result.output


def test_server_rejects_unsupported_username(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    result = runner.invoke(cli_mod.app, ["--server", "--server-username", "coder"])
    assert result.exit_code == 1
    assert "OpenCode V2 requires --server-username opencode" in result.output


def test_debug_flag_prepends_opencode_debug_args(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    runner.invoke(cli_mod.app, ["--runtime", "podman", "--debug", "--", "--resume"])
    (argv,) = captured_run
    tail = argv[argv.index(defaults.DEFAULT_IMAGE) + 1 :]
    assert tail == ["--print-logs", "--log-level", "DEBUG", "--resume"]
    assert "--log-level=debug" not in argv  # --debug alone doesn't turn on engine debug output


def test_debug_runtime_flag_adds_engine_debug_output_only(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    result = runner.invoke(
        cli_mod.app, ["--runtime", "podman", "--debug-runtime", "--", "--resume"]
    )
    (argv,) = captured_run
    assert "".join(("Running: " + cli_mod._safe_command(argv)).split()) in "".join(
        result.output.split()
    )
    assert argv[1] == "--log-level=debug"
    tail = argv[argv.index(defaults.DEFAULT_IMAGE) + 1 :]
    assert tail == ["--resume"]  # opencode's own debug args are NOT added


def test_debug_and_debug_runtime_are_independent_and_combinable(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    runner.invoke(
        cli_mod.app, ["--runtime", "podman", "--debug", "--debug-runtime", "--", "--resume"]
    )
    (argv,) = captured_run
    assert argv[1] == "--log-level=debug"
    tail = argv[argv.index(defaults.DEFAULT_IMAGE) + 1 :]
    assert tail == ["--print-logs", "--log-level", "DEBUG", "--resume"]


def test_no_worktree_mount_disables_autodetection(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        git_utils, "detect_worktree_parent", lambda _cwd: Path("/should/not/be/used")
    )
    runner.invoke(cli_mod.app, ["--runtime", "podman", "--no-worktree-mount"])
    (argv,) = captured_run
    assert not any("should/not/be/used" in flag for flag in argv)


def test_env_assignment_expands_host_references(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GCLOUD_PROJECT", "some-project")
    _write_config(
        isolated_home,
        'extra_envs = ["LIT=global", "P=${GCLOUD_PROJECT}", "Q=a${GCLOUD_PROJECT}b"]\n',
    )
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    assert {"LIT=global", "P=some-project", "Q=asome-projectb"} <= set(argv)


def test_env_assignment_skipped_when_reference_unset(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GCLOUD_PROJECT", raising=False)
    _write_config(isolated_home, 'extra_envs = ["P=${GCLOUD_PROJECT}", "LIT=1"]\n')
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    assert not any(a.startswith("P=") for a in argv)
    assert "LIT=1" in argv


def test_cli_env_assignment_overrides_config_value(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    _write_config(isolated_home, 'extra_envs = ["X=config"]\n')
    runner.invoke(cli_mod.app, ["--runtime", "podman", "--extra-env", "X=cli"])
    (argv,) = captured_run
    assert "X=cli" in argv
    assert "X=config" not in argv


def test_export_vars_sets_command_output(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    _write_config(
        isolated_home, '[export_vars]\nTOK = "echo secret"\nBAD = "false"\nNONE = "true"\n'
    )
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    assert "TOK=secret" in argv
    assert not any(a.startswith(("BAD=", "NONE=")) for a in argv)


def test_export_vars_precedence(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    _write_config(
        isolated_home,
        'extra_envs = ["A=cfg"]\n[export_vars]\nA = "echo cmd"\nB = "echo cmd"\nC = "echo cmd"\n',
    )
    runner.invoke(
        cli_mod.app, ["--runtime", "podman", "--extra-env", "B=cli", "--disable-env", "C"]
    )
    (argv,) = captured_run
    assert "A=cmd" in argv
    assert "A=cfg" not in argv
    assert "B=cli" in argv
    assert not any(a in argv for a in ("B=cmd", "C=cmd"))


def test_invalid_extra_env_flag_errors(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--extra-env", "=x"])
    assert result.exit_code == 1
    assert "invalid environment entry" in result.output


def test_extra_mount_path_that_does_not_exist_is_skipped(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--extra-mount", "/does/not/exist"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert not any("/does/not/exist" in flag for flag in argv)


def test_config_env_names_forwarded_bugzilla_redmine(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BUGZILLA_API_KEY", "bz-secret")
    monkeypatch.setenv("REDMINE_API_KEY", "rm-secret")
    _write_config(isolated_home, 'extra_envs = ["BUGZILLA_API_KEY", "REDMINE_API_KEY"]\n')
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    assert "BUGZILLA_API_KEY=bz-secret" in argv
    assert "REDMINE_API_KEY=rm-secret" in argv


def test_config_env_names_forwarded_pushover(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PUSHOVER_USER", "po-user")
    monkeypatch.setenv("PUSHOVER_TOKEN", "po-token")
    _write_config(isolated_home, 'extra_envs = ["PUSHOVER_USER", "PUSHOVER_TOKEN"]\n')
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    assert "PUSHOVER_USER=po-user" in argv
    assert "PUSHOVER_TOKEN=po-token" in argv


def test_debug_does_not_prepend_opencode_flags_for_other_entrypoints(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    runner.invoke(
        cli_mod.app,
        ["--runtime", "podman", "--debug", "--entrypoint", "/bin/bash", "--", "-lc", "echo hi"],
    )
    (argv,) = captured_run
    tail = argv[argv.index(defaults.DEFAULT_IMAGE) + 1 :]
    assert tail == ["-lc", "echo hi"]


def test_no_tty_runs_with_dash_i_only(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    assert "-i" in argv
    assert "-it" not in argv


def test_interactive_terminal_is_forwarded(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    terminfo = tmp_path / "terminfo"
    terminfo.mkdir()
    monkeypatch.setattr(terminal, "should_allocate_tty", lambda **_kwargs: True)
    monkeypatch.setattr(cli_mod, "HOST_TERMINFO", terminfo)
    monkeypatch.setenv("TERM", "xterm-kitty")
    monkeypatch.setenv("COLORTERM", "truecolor")
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    start, attach = captured_run
    assert "-it" in attach
    assert "TERM=xterm-kitty" in attach
    assert "COLORTERM=truecolor" in attach
    assert "TERMINFO_DIRS=/run/host-terminfo:" in start
    assert f"--mount=type=bind,source={terminfo},target=/run/host-terminfo,readonly" in start


def test_dumb_terminal_runs_without_tty(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(terminal, "should_allocate_tty", lambda **_kwargs: False)
    monkeypatch.setenv("TERM", "dumb")
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    assert "-i" in argv
    assert "-it" not in argv


def test_worktree_is_auto_mounted(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    parent = tmp_path / "main-checkout"
    parent.mkdir()
    monkeypatch.setattr(git_utils, "detect_worktree_parent", lambda _cwd: parent)
    result = runner.invoke(cli_mod.app, ["--runtime", "podman"])
    assert "Detected git worktree" in result.output
    (argv,) = captured_run
    assert any(str(parent) in flag for flag in argv)


def _write_config(home: Path, text: str) -> None:
    (home / ".config").mkdir(exist_ok=True)
    (home / ".config" / "ai-container.toml").write_text(text)


def test_config_default_agent_selects_entrypoint(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    _write_config(isolated_home, 'default_agent = "pi"\n')
    result = runner.invoke(cli_mod.app, ["--runtime", "podman"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert "/usr/bin/pi" in argv


def test_explicit_flag_beats_config_default_agent(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    _write_config(isolated_home, 'default_agent = "pi"\n')
    runner.invoke(cli_mod.app, ["--runtime", "podman", "--claude"])
    (argv,) = captured_run
    assert "/usr/local/bin/claude" in argv
    assert "/usr/bin/pi" not in argv


def test_image_from_config_file(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    _write_config(isolated_home, 'image = "localhost/ai:local"\n')
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    assert "localhost/ai:local" in argv
    assert defaults.DEFAULT_IMAGE not in argv


def test_image_flag_beats_config(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    _write_config(isolated_home, 'image = "localhost/ai:local"\n')
    runner.invoke(cli_mod.app, ["--runtime", "podman", "--image", "example.com/ai:ci"])
    (argv,) = captured_run
    assert "example.com/ai:ci" in argv
    assert "localhost/ai:local" not in argv


def test_no_pull_by_default(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pulled: list[str] = []
    monkeypatch.setattr(
        engine_ops, "pull_if_missing", lambda _engine, image, *, reporter: pulled.append(image)
    )
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    assert pulled == []


def test_pull_flag_pulls_image(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pulled: list[str] = []
    monkeypatch.setattr(
        engine_ops, "pull_if_missing", lambda _engine, image, *, reporter: pulled.append(image)
    )
    runner.invoke(cli_mod.app, ["--runtime", "podman", "--pull"])
    assert pulled == [defaults.DEFAULT_IMAGE]


def test_pull_from_config_file(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pulled: list[str] = []
    monkeypatch.setattr(
        engine_ops, "pull_if_missing", lambda _engine, image, *, reporter: pulled.append(image)
    )
    _write_config(isolated_home, "pull = true\n")
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    assert pulled == [defaults.DEFAULT_IMAGE]


def test_no_pull_flag_beats_config(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pulled: list[str] = []
    monkeypatch.setattr(
        engine_ops, "pull_if_missing", lambda _engine, image, *, reporter: pulled.append(image)
    )
    _write_config(isolated_home, "pull = true\n")
    runner.invoke(cli_mod.app, ["--runtime", "podman", "--no-pull"])
    assert pulled == []


def test_subcommand_beats_config_default_agent(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    _write_config(isolated_home, 'default_agent = "pi"\n')
    runner.invoke(cli_mod.app, ["--runtime", "podman", "codex"])
    (argv,) = captured_run
    assert "/usr/bin/codex" in argv
    assert "/usr/bin/pi" not in argv


def test_init_ignores_config_default_agent(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    _write_config(isolated_home, 'default_agent = "pi"\n')
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--init"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert argv[argv.index("--entrypoint") + 1] == "/usr/local/bin/init.sh"
    assert (isolated_home / ".pi/agent").is_dir()


@pytest.mark.parametrize("name", defaults.PROVIDER_KEY_ENVS)
def test_provider_keys_forwarded_without_values(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    monkeypatch.setenv(name, "secret")
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    assert argv[argv.index(name) - 1] == "-e"
    assert f"{name}=secret" not in argv


def test_provider_keys_absent_when_unset(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in defaults.PROVIDER_KEY_ENVS:
        monkeypatch.delenv(name, raising=False)
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    for name in defaults.PROVIDER_KEY_ENVS:
        assert name not in argv


def test_provider_keys_respect_disable_env(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in defaults.PROVIDER_KEY_ENVS:
        monkeypatch.setenv(name, "secret")
    runner.invoke(cli_mod.app, ["--runtime", "podman", "--disable-env", "ANTHROPIC_API_KEY"])
    (argv,) = captured_run
    assert "ANTHROPIC_API_KEY" not in argv
    assert "OPENAI_API_KEY" in argv


def test_provider_key_explicit_extra_env_wins(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "host-secret")
    runner.invoke(cli_mod.app, ["--runtime", "podman", "--extra-env", "ANTHROPIC_API_KEY=literal"])
    (argv,) = captured_run
    assert "ANTHROPIC_API_KEY=literal" in argv
    assert "ANTHROPIC_API_KEY" not in argv


@pytest.fixture
def agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A real listening AF_UNIX socket exported as $SSH_AUTH_SOCK (short path: sun_path limit)."""
    sock_path = Path(tempfile.mkdtemp()) / "agent.sock"
    with socket.socket(socket.AF_UNIX) as srv:
        srv.bind(str(sock_path))
        monkeypatch.setenv("SSH_AUTH_SOCK", str(sock_path))
        yield sock_path
    sock_path.unlink(missing_ok=True)
    sock_path.parent.rmdir()


@pytest.mark.parametrize("runtime", ["podman", "container"])
def test_ssh_agent_forwarded_by_default(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    agent: Path,
    runtime: str,
) -> None:
    runner.invoke(cli_mod.app, ["--runtime", runtime])
    (argv,) = captured_run
    if runtime == "container":
        assert "--ssh" in argv
    else:
        assert any(f"source={agent.parent}" in a for a in argv)
        assert f"SSH_AUTH_SOCK=/run/ssh-agent/{agent.name}" in argv


@pytest.mark.parametrize("runtime", ["podman", "container"])
def test_ssh_agent_disabled_by_config_and_flag_overrides(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    agent: Path,
    runtime: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relay: list[str] = []
    monkeypatch.setattr(cli_mod, "spawn_relay_chmod_fix", lambda *a, **k: relay.append("x"))
    _write_config(isolated_home, "ssh_agent = false\n")
    runner.invoke(cli_mod.app, ["--runtime", runtime])
    (argv,) = captured_run
    assert "--ssh" not in argv
    assert not any(str(agent) in a or a.startswith("SSH_AUTH_SOCK=") for a in argv)
    assert not relay
    captured_run.clear()
    runner.invoke(cli_mod.app, ["--runtime", runtime, "--ssh-agent"])
    (argv,) = captured_run
    if runtime == "container":
        assert "--ssh" in argv
    else:
        assert any(f"source={agent.parent}" in a for a in argv)
    assert bool(relay) == (runtime == "container")


@pytest.mark.parametrize("runtime", ["podman", "container"])
def test_no_ssh_agent_flag_overrides_config_true(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    agent: Path,
    runtime: str,
) -> None:
    runner.invoke(cli_mod.app, ["--runtime", runtime, "--no-ssh-agent"])
    (argv,) = captured_run
    assert "--ssh" not in argv
    assert not any(str(agent) in a for a in argv)


def test_disable_mounts_from_config_and_flag(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    for d in (".aws", ".kube", ".npm"):
        (isolated_home / d).mkdir()
    _write_config(
        isolated_home,
        'extra_mounts = ["~/.aws", "~/.kube", "~/.npm"]\ndisable_mounts = ["~/.aws"]\n',
    )
    runner.invoke(
        cli_mod.app, ["--runtime", "podman", "--disable-mount", str(isolated_home / ".kube")]
    )
    (argv,) = captured_run
    assert not _mount_flags_targeting(argv, "/home/coder/.aws")
    assert not _mount_flags_targeting(argv, "/home/coder/.kube")
    assert any(a.startswith(f"{isolated_home}/.npm:") for a in argv)


def test_disable_mount_rejects_relative_path(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--disable-mount", "rel/dir"])
    assert result.exit_code == 1
    assert "absolute" in result.output


def test_disable_mounts_parent_path_filters_config_mounts(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    (isolated_home / ".config/gh").mkdir(parents=True)
    _write_config(
        isolated_home, 'extra_mounts = ["~/.config/gh:ro"]\ndisable_mounts = ["~/.config"]\n'
    )
    runner.invoke(cli_mod.app, ["--runtime", "podman"])
    (argv,) = captured_run
    assert not _mount_flags_targeting(argv, "/home/coder/.config/gh")


def test_cli_extra_mount_wins_over_disabled_parent(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    for d in ("gh", "osc"):
        (isolated_home / ".config" / d).mkdir(parents=True)
    gh = isolated_home / ".config/gh"
    _write_config(
        isolated_home,
        'disable_mounts = ["~/.config"]\nextra_mounts = ["~/.config/gh", "~/.config/osc"]\n',
    )
    runner.invoke(cli_mod.app, ["--runtime", "podman", "--extra-mount", str(gh)])
    (argv,) = captured_run
    assert _mount_flags_targeting(argv, "/home/coder/.config/gh") == [
        f"{gh}:/home/coder/.config/gh"
    ]
    assert not _mount_flags_targeting(argv, "/home/coder/.config/osc")


def test_config_extra_mounts_merge_with_cli_and_relative_uses_cwd(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    tmp_path: Path,
) -> None:
    (workdir / "rel").mkdir()
    cli_dir = tmp_path / "cli-dir"
    cli_dir.mkdir()
    _write_config(isolated_home, 'extra_mounts = ["rel"]\n')
    runner.invoke(cli_mod.app, ["--runtime", "podman", "--extra-mount", str(cli_dir)])
    (argv,) = captured_run
    assert any(a.startswith(f"{workdir / 'rel'}:") for a in argv)
    assert any(a.startswith(f"{cli_dir}:") for a in argv)


def test_disable_envs_filters_builtins_and_extras_restore(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PUSHOVER_USER", "u")
    monkeypatch.setenv("PUSHOVER_TOKEN", "t")
    monkeypatch.setenv("BUGZILLA_API_KEY", "b")
    _write_config(
        isolated_home,
        'extra_envs = ["PUSHOVER_USER", "PUSHOVER_TOKEN", "BUGZILLA_API_KEY"]\n'
        'disable_envs = ["PUSHOVER_USER", "PUSHOVER_TOKEN"]\n',
    )
    runner.invoke(
        cli_mod.app,
        [
            "--runtime",
            "podman",
            "--disable-env",
            "BUGZILLA_API_KEY",
            "--extra-env",
            "PUSHOVER_TOKEN",
        ],
    )
    (argv,) = captured_run
    assert "PUSHOVER_USER=u" not in argv
    assert "BUGZILLA_API_KEY=b" not in argv
    assert argv.count("PUSHOVER_TOKEN=t") == 1


def test_extra_env_cli_restores_disabled_builtin(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REDMINE_API_KEY", "r")
    _write_config(isolated_home, 'extra_envs = ["REDMINE_API_KEY"]\n')
    runner.invoke(
        cli_mod.app,
        [
            "--runtime",
            "podman",
            "--disable-env",
            "REDMINE_API_KEY",
            "--extra-env",
            "REDMINE_API_KEY",
        ],
    )
    (argv,) = captured_run
    assert argv.count("REDMINE_API_KEY=r") == 1


def test_config_old_env_key_errors(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    _write_config(isolated_home, 'env = ["X"]\n')
    result = runner.invoke(cli_mod.app, ["--runtime", "podman"])
    assert result.exit_code == 1
    assert "extra_envs" in result.output


@pytest.mark.parametrize("old", ["--env", "--mount-extra"])
def test_removed_flags_are_forwarded_to_the_assistant(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    old: str,
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", old])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert argv[-1] == old


def test_shell_conflicts_with_other_entrypoint_flags(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    result = runner.invoke(cli_mod.app, ["--shell", "--claude"])
    assert result.exit_code == 1
    assert "--shell cannot be combined" in result.output


def test_shell_starts_new_container_with_bash_and_label(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine_ops, "find_running", lambda *a: None)
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--shell", "-c", "echo hi"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert argv[argv.index("--entrypoint") + 1] == "/bin/bash"
    assert f"{engine_ops.WORKDIR_LABEL}={workdir}" in argv
    assert argv[-2:] == ["-c", "echo hi"]


def test_shell_execs_into_running_container(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine_ops, "find_running", lambda *a: "ai-abc")
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--shell"])
    assert result.exit_code == 0, result.output
    assert captured_run == [["podman", "exec", "-i", "ai-abc", "/bin/bash"]]


def test_shell_execs_into_running_container_with_its_shell(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine_ops, "find_running", lambda *a: "ai-abc")
    monkeypatch.setattr(engine_ops, "container_shell", lambda *a: "/usr/bin/zsh")
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--shell"])
    assert result.exit_code == 0, result.output
    assert captured_run == [["podman", "exec", "-i", "ai-abc", "/usr/bin/zsh"]]


def test_shell_subcommand_starts_new_container(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine_ops, "find_running", lambda *a: None)
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "shell", "-c", "echo hi"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert argv[argv.index("--entrypoint") + 1] == "/bin/bash"
    assert argv[-2:] == ["-c", "echo hi"]


def _register_server(fp: FakeProcess, cwd: Path) -> None:
    fp.register(
        [
            "podman",
            "ps",
            "--filter",
            f"label={engine_ops.WORKDIR_LABEL}={cwd}",
            "--filter",
            "label=ai-container.opencode-server=true",
            "--format",
            "{{.Names}}",
        ],
        stdout="ai-service\n",
    )
    fp.register(["podman", "port", "ai-service", "4996/tcp"], stdout="0.0.0.0:5123\n")
    fp.register(["hostname", "-I"], stdout="192.168.1.2\n")


@pytest.mark.parametrize("flags", [[], ["--attach"], ["--server"]])
def test_reuses_only_directory_server(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    fp: FakeProcess,
    flags: list[str],
) -> None:
    _register_server(fp, workdir)
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", *flags])
    assert result.exit_code == 0, result.output
    assert "192.168.1.2:5123" in result.output
    if flags == ["--server"]:
        assert not captured_run
    else:
        (argv,) = captured_run
        assert argv[:2] == ["podman", "exec"]
        assert "ai-service" in argv
        assert argv[-1] == "/usr/local/bin/opencode-launch"
        assert "AI_CONTAINER_OPENCODE_ATTACH=true" in argv
        assert "AI_CONTAINER_OPENCODE_PORT=4996" in argv
        assert argv[argv.index("-w") + 1] == str(workdir)


def test_attach_password_override(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    fp: FakeProcess,
) -> None:
    _register_server(fp, workdir)
    result = runner.invoke(cli_mod.app, ["--attach", "--password", "override", "-c"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert "OPENCODE_PASSWORD=override" in argv
    assert argv[-1] == "-c"


def test_attach_missing_server_errors(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
) -> None:
    result = runner.invoke(cli_mod.app, ["--attach"])
    assert result.exit_code == 1
    assert "No OpenCode server" in result.output
    assert not captured_run


def test_no_attach_starts_network_server_and_uses_config_password(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
) -> None:
    config = isolated_home / ".config/opencode/service.json"
    config.parent.mkdir(parents=True)
    config.write_text('{"password": "saved-password"}')
    result = runner.invoke(cli_mod.app, ["--no-attach"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert "OPENCODE_PASSWORD=saved-password" in argv
    assert "/usr/local/bin/opencode-launch" in argv
    assert "-p" in argv
    assert "--rm" in argv


@pytest.mark.parametrize(
    "flags",
    [
        ["--attach", "--claude"],
        ["--attach", "--pi"],
        ["--attach", "--server"],
        ["--no-attach", "--shell"],
        ["--server-port", "65536"],
    ],
)
def test_invalid_service_combinations(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    flags: list[str],
) -> None:
    assert runner.invoke(cli_mod.app, flags).exit_code != 0


def test_reuse_rejects_different_requested_port(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    fp: FakeProcess,
) -> None:
    _register_server(fp, workdir)
    result = runner.invoke(cli_mod.app, ["--attach", "--server-port", "5124"])
    assert result.exit_code == 1
    assert "uses port 5123" in result.output


def _register_list(fp: FakeProcess) -> None:
    fp.register(
        [
            "podman",
            "ps",
            "--filter",
            f"label={engine_ops.WORKDIR_LABEL}",
            "--format",
            engine_ops._PS_FORMAT,
        ],
        stdout="ai-b\t/home/a\ttrue\nai-a\t/home/z\tfalse\n",
    )
    fp.register(
        ["podman", "inspect", "--format", engine_ops._INSPECT_FORMAT, "ai-b", "ai-a"],
        stdout=(
            '/ai-b\t["/usr/local/bin/opencode-launch"]\t["--continue"]'
            '\t["OPENCODE_PASSWORD=secret"]\n'
            '/ai-a\t["/bin/bash"]\tnull\t["HOME=/home/coder"]\n'
        ),
    )
    fp.register(["podman", "port", "ai-b", "4996/tcp"], stdout="0.0.0.0:4996\n")


@pytest.mark.parametrize("flags", [["list"], ["--list"]])
def test_list_prints_containers_sorted_by_workdir(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    fp: FakeProcess,
    flags: list[str],
) -> None:
    _register_list(fp)
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", *flags])
    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "ai-b - /home/a - /usr/local/bin/opencode-launch --continue - 4996 - ****",
        "ai-a - /home/z - /bin/bash - - - -",
    ]


def test_list_show_secrets_reveals_password(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, fp: FakeProcess
) -> None:
    _register_list(fp)
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "list", "--show-secrets"])
    assert result.exit_code == 0, result.output
    assert " - 4996 - secret" in result.output
    assert "****" not in result.output


def test_list_empty(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, fp: FakeProcess
) -> None:
    fp.register(
        [
            "podman",
            "ps",
            "--filter",
            f"label={engine_ops.WORKDIR_LABEL}",
            "--format",
            engine_ops._PS_FORMAT,
        ],
        stdout="",
    )
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "list"])
    assert result.exit_code == 0, result.output
    assert "No running ai-container containers." in result.output


def test_list_on_container_engine_message(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "container", "list"])
    assert result.exit_code == 0, result.output
    assert "not supported on the Apple `container` engine" in result.output


def test_show_secrets_requires_list(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    result = runner.invoke(cli_mod.app, ["--show-secrets"])
    assert result.exit_code == 1
    assert "--show-secrets requires --list" in result.output


def test_init_subcommand_uses_init_entrypoint(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "init"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert argv[argv.index("--entrypoint") + 1] == "/usr/local/bin/init.sh"


def test_server_subcommand_uses_detached_server(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "server", "--server-port", "5050"])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert "-d" in argv
    assert "0.0.0.0:5050:4996" in argv


def test_default_starts_detached_server_then_attaches(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    fp: FakeProcess,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(terminal, "should_allocate_tty", lambda **_kwargs: True)
    fp.register(["hostname", "-I"], stdout="192.168.1.2\n")
    for arg in ("--git-common-dir", "--git-dir"):
        fp.register(
            ["git", "-C", str(workdir), "rev-parse", "--path-format=absolute", arg], stdout=""
        )
    fp.register(
        [
            "podman",
            "ps",
            "--filter",
            f"label={engine_ops.WORKDIR_LABEL}={workdir}",
            "--filter",
            "label=ai-container.opencode-server=true",
            "--format",
            "{{.Names}}",
        ],
        stdout="",
    )
    result = runner.invoke(
        cli_mod.app, ["--runtime", "podman", "--server-port", "5051", "--", "--resume"]
    )
    assert result.exit_code == 0, result.output
    start, attach = captured_run
    assert "-d" in start
    assert "0.0.0.0:5051:4996" in start
    assert start[start.index("--entrypoint") + 1] == "/usr/local/bin/opencode"
    assert "serve" in start
    assert "-it" not in start
    assert "--resume" not in start
    assert attach[:2] == ["podman", "exec"]
    assert "AI_CONTAINER_OPENCODE_ATTACH=true" in attach
    assert attach[-1] == "--resume"


def _register_stop(fp: FakeProcess, workdir: Path, stdout: str) -> list[str]:
    ps = [
        "podman",
        "ps",
        "--filter",
        f"label={engine_ops.WORKDIR_LABEL}={workdir}",
        "--format",
        "{{.Names}}",
    ]
    fp.register(ps, stdout=stdout)
    return ps


def test_stop_removes_directory_containers(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    fp: FakeProcess,
) -> None:
    _register_stop(fp, workdir, "ai-a\nai-b\n")
    fp.register(["podman", "rm", "-f", "ai-a"], returncode=0)
    fp.register(["podman", "rm", "-f", "ai-b"], returncode=0)
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "stop"])
    assert result.exit_code == 0, result.output
    assert "Stopped ai-a" in result.output
    assert "Stopped ai-b" in result.output
    assert not captured_run


def test_stop_without_containers_notes(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, fp: FakeProcess
) -> None:
    _register_stop(fp, workdir, "")
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "stop"])
    assert result.exit_code == 0, result.output
    assert "No container running" in result.output


def test_stop_failure_is_reported(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, fp: FakeProcess
) -> None:
    _register_stop(fp, workdir, "ai-a\n")
    fp.register(["podman", "rm", "-f", "ai-a"], returncode=1, stderr="boom")
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "stop"])
    assert result.exit_code == 1
    assert "Cannot stop ai-a: boom" in result.output


def test_stop_unsupported_on_container_engine(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "container", "stop"])
    assert result.exit_code == 1
    assert "Stopping is not supported" in result.output


def test_pi_server_uses_socat_tcp_bridge(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    result = runner.invoke(
        cli_mod.app,
        [
            "--runtime",
            "podman",
            "--server",
            "--pi",
            "--server-port",
            "5052",
            "--model",
            "openai/gpt-5",
        ],
    )
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert "-d" in argv
    assert "0.0.0.0:5052:4996" in argv
    assert "ai-container.pi-server=true" in argv
    assert argv[argv.index("--entrypoint") + 1] == "/bin/sh"
    assert argv[-2] == "-c"
    assert "socat" in argv[-1]
    assert "TCP-LISTEN:4996,reuseaddr,fork" in argv[-1]
    assert "SYSTEM:/usr/bin/pi --mode rpc --model openai/gpt-5" in argv[-1]
    assert "Starting pi RPC server" in result.output
    assert "5052" in result.output
    assert not any(arg.startswith("OPENCODE_PASSWORD=") for arg in argv)


def test_pi_server_rejects_password(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    result = runner.invoke(cli_mod.app, ["--server", "--pi", "--password", "x"])
    assert result.exit_code == 1
    assert "--server-password is not used by pi RPC server mode" in result.output


def test_server_uses_config_default_pi(
    isolated_home: Path, workdir: Path, fake_engine_path: Path, captured_run: list[list[str]]
) -> None:
    _write_config(isolated_home, 'default_agent = "pi"\n')
    result = runner.invoke(
        cli_mod.app, ["--runtime", "podman", "--server", "--server-port", "5053"]
    )
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert "0.0.0.0:5053:4996" in argv
    assert "ai-container.pi-server=true" in argv


def test_server_rejects_non_rpc_config_default(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    _write_config(isolated_home, 'default_agent = "claude"\n')
    result = runner.invoke(cli_mod.app, ["--server"])
    assert result.exit_code == 1
    assert "--server supports only OpenCode and pi" in result.output


@pytest.mark.parametrize("flag", ["--opencode", "--claude", "--pi"])
def test_continue_subcommand_forwards_flag(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    flag: str,
) -> None:
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "continue", flag])
    assert result.exit_code == 0, result.output
    (argv,) = captured_run
    assert argv[-1] == "--continue"


def test_continue_subcommand_rejects_other_assistants(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    result = runner.invoke(cli_mod.app, ["continue", "--codex"])
    assert result.exit_code == 1
    assert "continue is only supported for OpenCode, Claude Code and pi" in result.output


def test_continue_subcommand_rejects_server_mode(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    result = runner.invoke(cli_mod.app, ["continue", "--server"])
    assert result.exit_code == 1
    assert "continue cannot be combined with server mode" in result.output


def test_attach_subcommand_requires_server(
    isolated_home: Path, workdir: Path, fake_engine_path: Path
) -> None:
    result = runner.invoke(cli_mod.app, ["attach"])
    assert result.exit_code == 1
    assert "No OpenCode server" in result.output


def test_help_subcommand_prints_help() -> None:
    result = runner.invoke(cli_mod.app, ["help"])
    assert result.exit_code == 0
    assert "tool_args" in result.output


def test_server_start_line(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    fp: FakeProcess,
) -> None:
    fp.register(["hostname", "-I"], stdout="192.168.1.2\n")
    fp.register(
        [
            "podman",
            "ps",
            "--filter",
            f"label={engine_ops.WORKDIR_LABEL}={workdir}",
            "--filter",
            "label=ai-container.opencode-server=true",
            "--format",
            "{{.Names}}",
        ],
        stdout="",
    )
    for arg in ("--git-common-dir", "--git-dir"):
        fp.register(
            ["git", "-C", str(workdir), "rev-parse", "--path-format=absolute", arg], stdout=""
        )
    result = runner.invoke(
        cli_mod.app, ["--runtime", "podman", "--server", "--server-port", "5050"]
    )
    assert result.exit_code == 0, result.output
    assert "Starting server - opencode:" in result.output
    assert "@192.168.1.2:5050" in result.output


def test_server_attach_line_has_no_creds(
    isolated_home: Path,
    workdir: Path,
    fake_engine_path: Path,
    captured_run: list[list[str]],
    fp: FakeProcess,
) -> None:
    _register_server(fp, workdir)
    result = runner.invoke(cli_mod.app, ["--runtime", "podman", "--attach"])
    assert result.exit_code == 0, result.output
    assert "Attaching to server - 192.168.1.2:5123" in result.output
    assert "Creds:" not in result.output
