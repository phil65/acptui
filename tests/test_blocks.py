"""The block cursor: select a conversation block, copy it, save it, maximize it."""

from typing import TYPE_CHECKING

from aclientp.schema.v2 import UpdateSessionNotification
import pytest

from acptui.config import Settings
from acptui.ui.app import AcpTui
from acptui.ui.block_actions import block_svg, block_text
from acptui.ui.widgets import conversation as conversation_module
from acptui.ui.widgets.blocks import AgentMessageView, NoticeView, ToolCallView, UserMessageView
from acptui.ui.widgets.terminal import TerminalView
from tests.test_app import SIZE, connected, send, stop_reason, until


if TYPE_CHECKING:
    from pathlib import Path

    from acptui.config import AgentSpec
    from acptui.ui.screens.session import SessionScreen


async def test_block_cursor_actions(
    demo_spec: AgentSpec, workdir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copied: list[str] = []
    monkeypatch.setattr(conversation_module.platformdirs, "user_downloads_path", lambda: tmp_path)
    app = AcpTui(Settings(), workdir, demo_spec)
    monkeypatch.setattr(app, "copy_to_clipboard", copied.append)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        await send(pilot, "/echo hello *world*")
        await until(pilot, lambda: stop_reason(screen) == "end_turn")
        await pilot.pause(0.2)
        conversation = screen.conversation

        await pilot.press("alt+up")
        block = conversation.block_cursor
        assert isinstance(block, AgentMessageView)
        assert block.has_class("-block-cursor")
        assert conversation.has_focus
        await pilot.press("c")
        assert copied == [block.source.strip()]
        assert "hello *world*" in copied[0]  # Markdown, not the rendered text

        await pilot.press("alt+up")
        assert isinstance(conversation.block_cursor, UserMessageView)
        await pilot.press("alt+down")
        assert conversation.block_cursor is block

        await pilot.press("v")
        [svg] = tmp_path.glob("acptui_block_*.svg")
        assert svg.read_text(encoding="utf-8").startswith("<svg")

        await pilot.press("m")
        assert screen.maximized is block
        await pilot.press("escape")
        assert screen.maximized is None
        await pilot.press("p")
        assert "hello *world*" in screen.prompt.text
        assert screen.prompt.has_focus
        assert conversation.block_cursor is None
        await pilot.press("c")  # no block selected: the key is typed
        assert screen.prompt.text.endswith("c")

        await pilot.press("alt+up", "escape")
        assert conversation.block_cursor is None
        assert screen.prompt.has_focus


async def test_tool_call_text(demo_spec: AgentSpec, workdir: Path) -> None:
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        await send(pilot, "/media")
        await until(pilot, lambda: stop_reason(screen) == "end_turn")
        await until(pilot, lambda: bool(screen.query(ToolCallView)))
        tool = screen.query(ToolCallView).first()
        assert block_text(tool).startswith(tool.entry.display_title)
        assert "<svg" in block_svg(tool)


async def test_old_blocks_are_pruned(demo_spec: AgentSpec, workdir: Path) -> None:
    app = AcpTui(Settings(max_blocks=3), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        for word in ("one", "two", "three"):
            assert screen.state is not None
            screen.state.stop_reason = None
            await send(pilot, f"/echo {word}")
            await until(pilot, lambda: stop_reason(screen) == "end_turn")
        await pilot.pause(0.2)
        assert len(screen.conversation.children) == 3
        assert screen.state is not None
        assert len(screen.state.entries) >= 6  # the session keeps everything
        assert "one" not in "".join(v.source for v in screen.query(AgentMessageView))


async def test_the_raw_view_follows_later_raw_output() -> None:
    """raw_output arriving after the raw view was opened is shown (it was skipped)."""
    from aclientp.schema.v2 import ToolCallLocation, ToolCallUpdate
    from textual.app import App

    from acptui.protocol.state import SessionState

    state = SessionState("s", "/")
    state.apply_tool_call(
        ToolCallUpdate(tool_call_id="t", title="Read", raw_input={"path": "a.py"})
    )
    entry = state.tool_calls["t"]
    view = ToolCallView(entry, state, "unified", expand="always")

    class ToolApp(App[None]):
        def compose(self):
            yield view

    app = ToolApp()
    async with app.run_test() as pilot:
        await view.refresh_entry()
        view.show_raw = True
        await view.rebuild()
        state.apply_tool_call(ToolCallUpdate(tool_call_id="t", raw_output={"lines": 3}))
        await view.refresh_entry()
        await pilot.pause()
        text = " ".join(str(s.render()) for s in view.query(".tool-text"))
        assert '"lines": 3' in text

        location = ToolCallLocation(path="/a.py", line=7)
        state.apply_tool_call(ToolCallUpdate(tool_call_id="t", locations=[location]))
        await view.refresh_entry()
        state.apply_tool_call(
            ToolCallUpdate(tool_call_id="t", locations=[ToolCallLocation(path="/a.py", line=9)])
        )
        await view.refresh_entry()
        await pilot.pause()
        lines = " ".join(str(s.render()) for s in view.query(".tool-locations"))
        assert "a.py:9" in lines


async def test_two_updates_between_draws_show_the_last_content() -> None:
    """A new item can get the address of the shown one, which the first update freed."""
    from aclientp.schema.v2 import ToolCallUpdate
    from textual.app import App

    from acptui.protocol.state import SessionState

    def output(text: str) -> ToolCallUpdate:
        content = [{"type": "content", "content": {"type": "text", "text": text}}]
        return ToolCallUpdate.model_validate({"toolCallId": "t", "content": content})

    state = SessionState("s", "/")
    state.apply_tool_call(output("start"))
    view = ToolCallView(state.tool_calls["t"], state, "unified", expand="always")

    class ToolApp(App[None]):
        def compose(self):
            yield view

    app = ToolApp()
    async with app.run_test():
        for number in range(200):
            state.apply_tool_call(output(f"skipped {number}"))
            state.apply_tool_call(output(f"last {number}"))
            await view.refresh_entry()
            shown = " ".join(str(s.render()) for s in view.query("#tool-body Static"))
            assert f"last {number}" in shown


def updates(screen: SessionScreen, *updates: dict[str, object]) -> None:
    """Handle ``session/update`` notifications as the connection does."""
    assert screen.state is not None
    for update in updates:
        params = {"sessionId": screen.state.session_id, "update": update}
        screen.session_update(UpdateSessionNotification.model_validate(params))


@pytest.mark.parametrize("terminal_id", ["call:1", "functions.bash.0", "a/b c"])
async def test_any_terminal_id_is_shown(
    terminal_id: str, demo_spec: AgentSpec, workdir: Path
) -> None:
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        terminal = {"type": "terminal", "terminalId": terminal_id}
        updates(
            screen,
            {"sessionUpdate": "tool_call_update", "toolCallId": "t", "content": [terminal]},
            {"sessionUpdate": "terminal_update", "terminalId": terminal_id, "command": "make"},
        )
        await until(pilot, lambda: bool(screen.query(TerminalView)))
        header = screen.query(TerminalView).first().query_one(".terminal-header")
        await until(pilot, lambda: "$ make" in str(header.render()))


async def test_a_notice_with_an_unknown_severity_is_shown(
    demo_spec: AgentSpec, workdir: Path
) -> None:
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        updates(
            screen,
            {"sessionUpdate": "notice", "severity": "_acme.high", "title": "Custom"},
            {"sessionUpdate": "notice", "severity": "error", "title": "Broken"},
        )
        await until(pilot, lambda: len(screen.query(NoticeView)) == 2)
        custom, broken = screen.query(NoticeView)
        assert "Custom" in str(custom.render())
        assert not custom.has_class("-error")
        assert broken.has_class("-error")


async def test_long_tool_output_scrolls_and_expands_when_maximized(
    demo_spec: AgentSpec, workdir: Path
) -> None:
    """#24: long tool text is scrollable and loses its 30-row cap when maximized."""
    from textual.containers import VerticalScroll

    from acptui.ui.widgets.blocks import ToolCallView

    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=(100, 50)) as pilot:
        screen = await connected(pilot, app)
        lines = "\n".join(f"test {i} ... ok" for i in range(1, 45)) + "\nFAILED at line 45"
        updates(
            screen,
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "long-out",
                "kind": "execute",
                "title": "Run tests",
                "status": "completed",
                "content": [{"type": "content", "content": {"type": "text", "text": lines}}],
            },
        )
        await until(pilot, lambda: bool(screen.query(ToolCallView)))
        await pilot.pause(0.1)
        tool = screen.query_one(ToolCallView)
        scroller = tool.query_one(".tool-text-scroll", VerticalScroll)
        assert scroller.region.height == 30
        assert scroller.max_scroll_y > 0
        # Maximizing removes the 30-row height limit so the full output can be seen
        screen.maximize(tool, container=False)
        await pilot.pause(0.1)
        assert scroller.region.height > 30
