"""Agent registry and the config file."""

import sys
from typing import TYPE_CHECKING

from aclientp.schema.v2 import McpServerStdio
import pytest

from acptui.config import (
    BUILTIN_AGENTS,
    AgentSpec,
    ConfigError,
    McpServerConfig,
    Settings,
    command_spec,
    expand_env,
    load_settings,
    split_command,
    url_spec,
)
from acptui.setup import build_setup


if TYPE_CHECKING:
    from pathlib import Path


def test_builtin_registry() -> None:
    ids = {spec.id for spec in BUILTIN_AGENTS}
    assert {"claude", "codex", "gemini", "opencode", "agentpool", "demo"} <= ids
    demo = next(spec for spec in BUILTIN_AGENTS if spec.id == "demo")
    assert demo.available


def test_spec_needs_command_or_url() -> None:
    with pytest.raises(ValueError, match="exactly one"):
        AgentSpec(id="x", name="x")
    with pytest.raises(ValueError, match="exactly one"):
        AgentSpec(id="x", name="x", command=("a",), url="http://x")


def test_env_expansion(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ACPTUI_TEST_KEY", "secret")
    spec = url_spec("https://x/acp", {"Authorization": "Bearer ${ACPTUI_TEST_KEY}"})

    assert spec.is_remote
    assert spec.available
    assert spec.resolved_headers() == {"Authorization": "Bearer secret"}
    assert expand_env("${ACPTUI_UNSET_VARIABLE}x") == "x"


def test_load_settings(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        """
default_agent = "mine"
theme = "nord"
diff_view = "split"

[agents.mine]
name = "Mine"
command = "my-agent --acp"
env = { A = "1" }

[agents.codex]
command = ["custom-codex"]
""",
        encoding="utf-8",
    )

    settings = load_settings(path)

    assert settings.diff_view == "split"
    mine = settings.find_agent("mine")
    assert mine is not None
    assert mine.command == ("my-agent", "--acp")
    assert mine.resolved_env() == {"A": "1"}
    codex = settings.find_agent("codex")
    assert codex is not None
    assert codex.command == ("custom-codex",)
    assert len(settings.all_agents()) == len(BUILTIN_AGENTS) + 1


def test_missing_file_gives_defaults(tmp_path: Path) -> None:
    settings = load_settings(tmp_path / "nope.toml")
    assert settings.default_agent is None
    assert settings.diff_view == "auto"


@pytest.mark.parametrize(
    "content",
    [
        "not toml [",
        "diff_view = 'sideways'",
        "[agents.x]\nname = 'x'",
        "[agents.x]\ncommand = 'agent \"oops'",
    ],
)
def test_invalid_config(tmp_path: Path, content: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_settings(path)


def test_command_spec() -> None:
    spec = command_spec(["/usr/bin/agent", "--acp"])
    assert spec.name == "agent"
    assert spec.target == "/usr/bin/agent --acp"


@pytest.mark.parametrize(
    ("command", "words"),
    [
        ("my-agent --acp", ["my-agent", "--acp"]),
        ("my-agent --name \"a b\" 'c d'", ["my-agent", "--name", "a b", "c d"]),
        ('"/opt/my agents/agent" --flag', ["/opt/my agents/agent", "--flag"]),
        ('agent --name="a b"', ["agent", "--name=a b"]),
        (r"agent a\ b", ["agent", "a b"]),
    ],
)
def test_split_command_posix(command: str, words: list[str]) -> None:
    assert split_command(command, posix=True) == words


@pytest.mark.parametrize(
    ("command", "words"),
    [
        (r"C:\path\to\agent.exe --acp", [r"C:\path\to\agent.exe", "--acp"]),
        (r'"C:\Program Files\x.exe" --flag', [r"C:\Program Files\x.exe", "--flag"]),
        (r"'C:\my agents\x.exe'", [r"C:\my agents\x.exe"]),
        (r'agent --name "a b"', ["agent", "--name", "a b"]),
        (r'agent ""', ["agent", ""]),
    ],
)
def test_split_command_windows(command: str, words: list[str]) -> None:
    assert split_command(command, posix=False) == words


def test_split_command_follows_the_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    monkeypatch.setattr(os, "name", "nt")
    assert split_command(r"C:\x\agent.exe") == [r"C:\x\agent.exe"]
    monkeypatch.setattr(os, "name", "posix")
    assert split_command(r"C:\x\agent.exe") == ["C:xagent.exe"]


@pytest.mark.parametrize("posix", [True, False])
def test_split_command_unbalanced_quote(posix: bool) -> None:
    with pytest.raises(ValueError, match="no closing quotation"):
        split_command('agent "oops', posix=posix)


def test_config_command_with_quotes(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        """[agents.mine]\ncommand = '"/opt/my agents/agent" --name "a b"'\n""", encoding="utf-8"
    )
    mine = load_settings(path).find_agent("mine")
    assert mine is not None
    assert mine.command == ("/opt/my agents/agent", "--name", "a b")


def test_agent_environment_options(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        """
[agents.claude]
use_login = true
env = { EXTRA = "1" }

[agents.mine]
command = "my-agent"
drop_env = ["HTTP_PROXY"]
""",
        encoding="utf-8",
    )

    settings = load_settings(path)

    claude = settings.find_agent("claude")
    builtin = next(spec for spec in BUILTIN_AGENTS if spec.id == "claude")
    assert claude is not None
    assert claude.use_login
    assert claude.command == builtin.command  # adjusted, not replaced
    assert claude.name == builtin.name
    assert claude.install == builtin.install
    assert claude.env == {"EXTRA": "1"}
    mine = settings.find_agent("mine")
    assert mine is not None
    assert not mine.use_login
    assert mine.drop_env == ("HTTP_PROXY",)


def test_process_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "ANTHROPIC_API_KEY": "",
        "OPENAI_API_KEY": "sk-test",
        "ANTHROPIC_BASE_URL": "https://gateway.invalid",
        "CLAUDE_CODE_OAUTH_TOKEN": "login",
        "HTTP_PROXY": "http://proxy.invalid",
        "ACPTUI_TEST_VALUE": "x",
    }.items():
        monkeypatch.setenv(name, value)
    plain = AgentSpec(id="a", name="a", command=("a",), env={"OWN": "${ACPTUI_TEST_VALUE}"})
    login = plain.model_copy(update={"use_login": True, "drop_env": ("HTTP_PROXY",)})

    env = plain.process_env()
    assert "ANTHROPIC_API_KEY" not in env  # empty credentials never pass
    assert env["OPENAI_API_KEY"] == "sk-test"
    assert env["ANTHROPIC_BASE_URL"] == "https://gateway.invalid"
    assert env["HTTP_PROXY"] == "http://proxy.invalid"
    assert env["OWN"] == "x"
    assert "PATH" in env
    env = login.process_env()
    assert "OPENAI_API_KEY" not in env
    assert "ANTHROPIC_BASE_URL" not in env
    assert "HTTP_PROXY" not in env
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "login"
    assert env["OWN"] == "x"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows guesses the user's directory")
def test_directories_and_commands_of_an_unknown_user() -> None:
    settings = Settings(
        additional_directories=["~no-such-user/src"],
        mcp_servers=[McpServerConfig(name="tool", command="~no-such-user/tool")],
    )
    spec = settings.find_agent("demo")
    assert spec is not None
    setup = build_setup(settings, spec, additional_directories=["~"])
    unknown, home = setup.additional_directories
    assert unknown.endswith("/~no-such-user/src")
    assert "~" not in home
    (server,) = setup.mcp_servers
    assert isinstance(server, McpServerStdio)
    assert server.command.endswith("/~no-such-user/tool")
