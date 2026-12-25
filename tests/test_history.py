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
