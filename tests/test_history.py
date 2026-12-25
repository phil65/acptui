"""The prompt history file."""

from pathlib import Path
from typing import TYPE_CHECKING

from textual.app import App

from acptui import history as history_module
from acptui.config import Settings
from acptui.history import History
from acptui.ui.app import AcpTui
from acptui.ui.widgets.prompt import PromptInput
from tests.test_app import SIZE, connected, send, session, stop_reason, until


if TYPE_CHECKING:
    import pytest
    from textual.app import ComposeResult

    from acptui.config import AgentSpec


def test_history_file_round_trip(tmp_path: Path) -> None:
    history = History(tmp_path / "h" / "history.jsonl")
    assert history.load() == []
    assert history.append("first", cwd="/a")
    assert history.append("first")
    assert history.append("ls -la", shell=True)
    with (tmp_path / "h" / "history.jsonl").open("a", encoding="utf-8") as file:
        file.write("not json\n")
    assert history.texts(shell=False) == ["first"]  # repeats in a row collapse
    assert history.texts(shell=True) == ["ls -la"]
    assert history.load()[0].cwd == "/a"


def test_history_skips_entries_with_a_bad_time(tmp_path: Path) -> None:
    path = tmp_path / "history.jsonl"
    path.write_text(
        '{"text": "kept", "time": 1.5}\n{"text": "null time", "time": null}\n'
        '{"text": "text time", "time": "soon"}\n',
        encoding="utf-8",
    )
    history = History(path)
    assert [entry.text for entry in history.load()] == ["kept"]  # raised TypeError
    assert history.texts(shell=False) == ["kept"]


def test_history_is_trimmed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(history_module, "MAX_ENTRIES", 3)
    history = History(tmp_path / "history.jsonl")
    for index in range(7):
        history.append(f"p{index}")
    assert history.texts(shell=False) == ["p4", "p5", "p6"]


async def test_history_outlives_the_app(demo_spec: AgentSpec, workdir: Path) -> None:
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        await send(pilot, "/echo remember this")
        await until(pilot, lambda: stop_reason(screen) == "end_turn")
        await app.action_quit()

    again = AcpTui(Settings(), workdir, demo_spec)
    async with again.run_test(size=SIZE) as pilot:
        await connected(pilot, again)
        prompt = session(again).prompt
        prompt.focus()
        await pilot.press("up")
        assert prompt.text == "/echo remember this"
        await again.action_quit()

    off = AcpTui(Settings(history=False), workdir, demo_spec)
    async with off.run_test(size=SIZE) as pilot:
        await connected(pilot, off)
        assert session(off).prompt.prompt_history == []


class _PromptApp(App[None]):
    def compose(self) -> ComposeResult:
        yield PromptInput(Path.cwd())


async def test_browsing_the_history_keeps_the_unfinished_text() -> None:
    app = _PromptApp()
    async with app.run_test(size=(60, 20)) as pilot:
        prompt = app.query_one(PromptInput)
        prompt.prompt_history = ["older", "newer"]
        prompt.focus()
        await pilot.press(*"draft", "up")
        assert prompt.text == "newer"
        await pilot.press("up")
        assert prompt.text == "older"
        await pilot.press("down", "down")
        assert prompt.text == "draft"
        assert prompt.cursor_location == (0, 5)


async def test_the_history_opens_from_the_first_visual_line() -> None:
    app = _PromptApp()
    async with app.run_test(size=(30, 20)) as pilot:
        prompt = app.query_one(PromptInput)
        prompt.prompt_history = ["old prompt"]
        prompt.focus()
        text = "a paragraph that wraps " * 4
        prompt.load_text(text)
        prompt.move_cursor(prompt.document.end)
        await pilot.pause()
        height = prompt.wrapped_document.height
        assert height > 1

        await pilot.press(*["up"] * (height - 1))
        assert prompt.text == text
        await pilot.press("up")
        assert prompt.text == "old prompt"
        await pilot.press("down")
        assert prompt.text == text


def test_non_utf8_files_are_handled_gracefully(tmp_path: Path) -> None:
    """#30: non-UTF-8 bytes in history, recent sessions, and config.toml do not crash."""
    import json

    import pytest

    from acptui.config import ConfigError, load_settings
    from acptui.recent import RecentSessions

    hist_file = tmp_path / "history.jsonl"
    valid_line = json.dumps({"text": "good prompt", "shell": False, "cwd": "/w", "time": 1.0})
    hist_file.write_bytes(b"\xff\xfe bad line\n" + valid_line.encode() + b"\n")
    history = History(hist_file)
    assert [e.text for e in history.load()] == ["good prompt"]
    assert history.append("another")

    rec_file = tmp_path / "sessions.jsonl"
    rec_line = json.dumps({
        "agent_id": "demo",
        "agent_name": "Demo",
        "command": [],
        "url": None,
        "session_id": "s1",
        "cwd": "/w",
        "title": "Good",
        "time": 1.0,
    })
    rec_file.write_bytes(b"\xff\xfe bad\n" + rec_line.encode() + b"\n")
    recent = RecentSessions(rec_file)
    assert [s.session_id for s in recent.load()] == ["s1"]

    cfg_file = tmp_path / "config.toml"
    cfg_file.write_bytes(b"\xff\xfe not utf8")
    with pytest.raises(ConfigError, match="invalid config file"):
        load_settings(cfg_file)


async def test_history_keeps_edits_and_does_not_get_stuck_on_completions() -> None:
    """#35: edits to recalled prompts are kept while browsing, and up passes slash commands."""
    from aclientp.schema.v2 import Command

    from acptui.ui.widgets.prompt import CompletionList

    class _AppWithCompletions(App[None]):
        def compose(self) -> ComposeResult:
            yield CompletionList()
            yield PromptInput(Path.cwd())

        def on_mount(self) -> None:
            self.query_one(PromptInput).completion_list = self.query_one(CompletionList)

    app = _AppWithCompletions()
    async with app.run_test(size=(60, 20)) as pilot:
        prompt = app.query_one(PromptInput)
        prompt.commands = [Command(name="tour", description="Take a tour")]
        prompt.prompt_history = ["oldest", "/tour", "newest"]
        prompt.focus()

        # Recall "newest", edit it, step up past "/tour" to "oldest", then back down
        await pilot.press("up")
        assert prompt.text == "newest"
        await pilot.press(*" edited")
        assert prompt.text == "newest edited"
        await pilot.press("up")
        await pilot.pause(0.05)
        assert prompt.text == "/tour"
        assert prompt.completion_list is not None
        assert not prompt.completion_list.is_shown
        await pilot.press("up")
        assert prompt.text == "oldest"
        await pilot.press("down", "down")
        assert prompt.text == "newest edited"


async def test_status_bar_reserves_space_for_activity_at_80_columns() -> None:
    """#52: long model/mode names do not push 'working' out of the status line at 80 cols."""
    from aclientp.schema.v2 import (
        RunningStateSessionUpdate,
        SelectSessionConfigOption,
        SessionConfigSelectOption,
    )

    from acptui.protocol.state import SessionState
    from acptui.ui.widgets.status import StatusBar

    class _StatusApp(App[None]):
        def compose(self) -> ComposeResult:
            yield StatusBar()

    state = SessionState("s1", "/work")
    state.apply(RunningStateSessionUpdate())
    state.set_config_options([
        SelectSessionConfigOption(
            config_id="model",
            name="Model",
            category="model",
            current_value="opus",
            options=[
                SessionConfigSelectOption(
                    value="opus", name="Claude Opus 5.6 (1M context window extended edition)"
                )
            ],
        ),
        SelectSessionConfigOption(
            config_id="mode",
            name="Mode",
            category="mode",
            current_value="auto",
            options=[SessionConfigSelectOption(value="auto", name="Autonomous editing mode")],
        ),
    ])
    app = _StatusApp()
    async with app.run_test(size=(80, 10)) as pilot:
        bar = app.query_one(StatusBar)
        bar.agent = "Claude"
        bar.connection_state = "connected"
        bar.state = state
        bar.refresh_status()
        await pilot.pause(0.05)
        left = bar.query_one("#status-left")
        assert left.region.width >= len("⠋ working  Claude")

        # Nothing is cut where everything fits
        bar.state = SessionState("s2", "/work")
        bar.agent = "Pi"
        bar.account = "x" * 70
        bar.refresh_status()
        await pilot.pause(0.05)
        right = bar.query_one("#status-right")
        assert right.content_size.width == 70
