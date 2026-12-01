from __future__ import annotations

import re
from pathlib import Path

import pytest

from ai_container import config
from ai_container.models import MountAccess, MountEntry


def test_config_path_defaults_to_dot_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AI_CONTAINER_CONFIG", raising=False)
    assert config.config_path(tmp_path) == tmp_path / ".config" / "ai-container.toml"


def test_config_path_honors_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    override = tmp_path / "elsewhere.toml"
    monkeypatch.setenv("AI_CONTAINER_CONFIG", str(override))
    assert config.config_path(tmp_path) == override


def test_load_config_missing_file_returns_defaults(tmp_path: Path) -> None:
    result = config.load_config(tmp_path / "does-not-exist.toml")
    assert result == config.LauncherConfig()


def test_load_config_reads_add_hosts_and_env(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text(
        'add_hosts = ["openqa-ai.qam.suse.cz:169.254.1.2"]\n'
        'extra_envs = ["OPENQA_HOST", "OPENQA_TOKEN"]\n'
    )
    result = config.load_config(path)
    assert result.add_hosts == ("openqa-ai.qam.suse.cz:169.254.1.2",)
    assert result.extra_envs == ("OPENQA_HOST", "OPENQA_TOKEN")


def test_load_config_default_agent_defaults_to_opencode(tmp_path: Path) -> None:
    assert config.load_config(tmp_path / "missing.toml").default_agent == "opencode"


def test_load_config_reads_default_agent(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text('default_agent = "pi"\n')
    assert config.load_config(path).default_agent == "pi"


def test_load_config_image_defaults_to_builtin(tmp_path: Path) -> None:
    assert (
        config.load_config(tmp_path / "missing.toml").image
        == "git.sh.cvut.cz:5005/pdostal/ai-container:latest"
    )


def test_load_config_reads_image(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text('image = "localhost/ai:local"\n')
    assert config.load_config(path).image == "localhost/ai:local"


def test_load_config_rejects_blank_image(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text('image = " "\n')
    with pytest.raises(config.ConfigError, match="image"):
        config.load_config(path)


def test_load_config_rejects_non_string_image(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text("image = 1\n")
    with pytest.raises(config.ConfigError, match="image"):
        config.load_config(path)


def test_load_config_pull_defaults_to_false(tmp_path: Path) -> None:
    assert config.load_config(tmp_path / "missing.toml").pull is False


def test_load_config_reads_pull(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text("pull = true\n")
    assert config.load_config(path).pull is True


def test_load_config_rejects_non_bool_pull(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text('pull = "yes"\n')
    with pytest.raises(config.ConfigError, match="pull"):
        config.load_config(path)


def test_load_config_rejects_unknown_default_agent(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text('default_agent = "nope"\n')
    with pytest.raises(config.ConfigError, match="default_agent"):
        config.load_config(path)


def test_load_config_rejects_non_string_default_agent(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text("default_agent = 1\n")
    with pytest.raises(config.ConfigError, match="default_agent"):
        config.load_config(path)


def test_load_config_reads_extra_network_args(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text('extra_network_args = ["--network=pasta:-i,dummy0"]\n')
    assert config.load_config(path).extra_network_args == ("--network=pasta:-i,dummy0",)


def test_load_config_rejects_non_list_extra_network_args(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text('extra_network_args = "nope"\n')
    with pytest.raises(config.ConfigError):
        config.load_config(path)


def test_load_config_rejects_malformed_toml(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text("this is not [valid toml\n")
    with pytest.raises(config.ConfigError):
        config.load_config(path)


def test_load_config_rejects_non_list_add_hosts(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text('add_hosts = "not-a-list"\n')
    with pytest.raises(config.ConfigError):
        config.load_config(path)


def test_load_config_rejects_non_string_items(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text("add_hosts = [1, 2]\n")
    with pytest.raises(config.ConfigError):
        config.load_config(path)


def test_load_config_rejects_invalid_env(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text('extra_envs = "NOT_A_LIST"\n')
    with pytest.raises(config.ConfigError):
        config.load_config(path)


def test_load_config_ignores_unknown_keys(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text('unrelated = "value"\n')
    result = config.load_config(path)
    assert result == config.LauncherConfig()


def test_load_config_reads_workspaces_and_auto_workspaces(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text(
        "auto_workspaces = true\n"
        "\n"
        '[[workspace]]\nname = "frontend"\ndirs = ["/repos/app", "/repos/shared"]\n'
        "\n"
        '[[workspace]]\nname = "backend"\ndirs = ["/repos/api"]\n'
    )
    result = config.load_config(path)
    assert result.auto_workspaces is True
    assert result.workspaces == (
        config.Workspace(name="frontend", dirs=(Path("/repos/app"), Path("/repos/shared"))),
        config.Workspace(name="backend", dirs=(Path("/repos/api"),)),
    )


def test_load_config_rejects_non_bool_auto_workspaces(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text('auto_workspaces = "yes"\n')
    with pytest.raises(config.ConfigError):
        config.load_config(path)


def test_load_config_rejects_workspace_missing_name(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text('[[workspace]]\ndirs = ["/repos/app"]\n')
    with pytest.raises(config.ConfigError):
        config.load_config(path)


def test_load_config_rejects_workspace_missing_dirs(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text('[[workspace]]\nname = "frontend"\n')
    with pytest.raises(config.ConfigError):
        config.load_config(path)


def test_load_config_rejects_workspace_empty_dirs(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text('[[workspace]]\nname = "frontend"\ndirs = []\n')
    with pytest.raises(config.ConfigError):
        config.load_config(path)


def test_load_config_rejects_non_list_workspace(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text('workspace = "not-a-list"\n')
    with pytest.raises(config.ConfigError):
        config.load_config(path)


def test_load_config_rejects_non_table_workspace_entry(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text("workspace = [1]\n")
    with pytest.raises(config.ConfigError):
        config.load_config(path)


def test_load_config_rejects_old_env_key(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text('env = ["X"]\n')
    with pytest.raises(config.ConfigError, match="extra_envs"):
        config.load_config(path)


def test_load_config_reads_new_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / "ai-container.toml"
    path.write_text(
        "ssh_agent = false\n"
        'disable_envs = ["A"]\n'
        'disable_mounts = ["~/.aws", "/opt/x"]\n'
        'extra_mounts = ["~/src", "rel/dir"]\n'
    )
    result = config.load_config(path)
    assert result.ssh_agent is False
    assert result.disable_envs == ("A",)
    assert result.disable_mounts == (tmp_path / ".aws", Path("/opt/x"))
    assert result.extra_mounts == (MountEntry(tmp_path / "src"), MountEntry(Path("rel/dir")))


@pytest.mark.parametrize(
    "line",
    [
        'ssh_agent = "no"',
        "disable_envs = [1]",
        'disable_mounts = "x"',
        'extra_mounts = "x"',
        'extra_mounts = ["a:b"]',
        'extra_mounts = ["a:/b:c"]',
        'extra_mounts = [":ro"]',
        'extra_mounts = ["a:b:c:ro"]',
        'extra_envs = ["=x"]',
        'extra_envs = ["BAD NAME"]',
        'disable_envs = ["1A"]',
        'disable_mounts = ["relative/dir"]',
        'disable_mounts = ["/a/../b"]',
    ],
)
def test_load_config_rejects_bad_new_keys(tmp_path: Path, line: str) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text(line + "\n")
    with pytest.raises(config.ConfigError):
        config.load_config(path)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("/a", MountEntry(Path("/a"))),
        ("/a:ro", MountEntry(Path("/a"), None, MountAccess.READ_ONLY)),
        ("/a:rw", MountEntry(Path("/a"))),
        ("/a:/b", MountEntry(Path("/a"), Path("/b"))),
        ("/a:/b:ro", MountEntry(Path("/a"), Path("/b"), MountAccess.READ_ONLY)),
    ],
)
def test_parse_mount(raw: str, expected: MountEntry) -> None:
    assert config.parse_mount(raw, source="t") == expected


def test_load_config_reads_env_assignments(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text('extra_envs = ["A", "B=1", "C=${A}/x"]\n')
    assert config.load_config(path).extra_envs == ("A", "B=1", "C=${A}/x")


def test_load_config_reads_export_vars(tmp_path: Path) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text('[export_vars]\nGH_TOKEN = "gh auth token"\n')
    assert config.load_config(path).export_vars == {"GH_TOKEN": "gh auth token"}


@pytest.mark.parametrize(
    "text",
    [
        'export_vars = ["A"]',
        "[export_vars]\nA = 1",
        '[export_vars]\nA = ""',
        '[export_vars]\n"BAD NAME" = "x"',
    ],
)
def test_load_config_rejects_bad_export_vars(tmp_path: Path, text: str) -> None:
    path = tmp_path / "ai-container.toml"
    path.write_text(text + "\n")
    with pytest.raises(config.ConfigError):
        config.load_config(path)


def test_example_file_loads_and_is_all_defaults() -> None:
    example = Path(__file__).parent.parent / "ai-container.toml.example"
    assert config.load_config(example) == config.LauncherConfig()


def test_example_file_samples_parse_when_uncommented(tmp_path: Path) -> None:
    example = Path(__file__).parent.parent / "ai-container.toml.example"
    lines = re.sub(r"^# (?=[a-z_]+ = |\[\[)", "", example.read_text(), flags=re.M)
    path = tmp_path / "ai-container.toml"
    path.write_text(lines)
    result = config.load_config(path)
    assert result.ssh_agent is False
    assert result.disable_mounts and result.extra_mounts and result.workspaces
