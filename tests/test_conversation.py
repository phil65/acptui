"""ConversationView: rendering bursts of changes."""

import base64
from typing import TYPE_CHECKING

from aclientp.schema.v2 import (
    AgentMessageChunk,
    AgentThoughtChunk,
    Content,
    CursorUpdate,
    RunningStateSessionUpdate,
    Terminal,
    TerminalExitStatus,
    TerminalOutputChunk,
    TerminalUpdate,
    TextContent,
    ToolCallSessionUpdate,
)
from textual.app import App, ComposeResult

from acptui.protocol.state import SessionState
from acptui.ui.agent_log import AgentLog
from acptui.ui.widgets.blocks import AgentMessageView, ThoughtView, ToolCallView
from acptui.ui.widgets.conversation import ConversationView
from acptui.ui.widgets.terminal import TerminalView
from tests.helpers import wait_for


if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest


class ConversationApp(App[None]):
    def compose(self) -> ComposeResult:
        yield ConversationView(AgentLog())


async def test_a_burst_of_updates_is_mounted_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """A view per update with a layout each made long sessions render for minutes."""
    state = SessionState("s", "/work")
    app = ConversationApp()
    async with app.run_test() as pilot:
        view = app.query_one(ConversationView)
        view.show(state)
        mounts: list[str] = []
        for name in ("mount", "mount_all"):
            method = getattr(view, name)

            def counting(*args: object, _method: Callable[..., object] = method, **kwargs: object):
                mounts.append("mount")
                return _method(*args, **kwargs)

            monkeypatch.setattr(view, name, counting)
        for index in range(200):
            started = ToolCallSessionUpdate(
                tool_call_id=f"t{index}", title=f"Read {index}", kind="read", status="pending"
            )
            done = ToolCallSessionUpdate(
                tool_call_id=f"t{index}",
                status="completed",
                content=[Content(content=TextContent(text=f"result {index}"))],
            )
            view.push(state.apply(started))
            view.push(state.apply(done))
        for word in ("one ", "two ", "three"):
            view.push(
                state.apply(AgentThoughtChunk(message_id="m", content=TextContent(text=word)))
            )

        await wait_for(lambda: view._queue.empty() and len(view.query(ToolCallView)) == 200)
        await pilot.pause()
        assert len(mounts) <= 2
        tools = list(view.query(ToolCallView))
        assert all(tool.entry.status == "completed" for tool in tools)
        # Composed from the latest state: a finished read with output is collapsed
        assert not any(tool.expanded for tool in tools)
        assert "result 199" in str(tools[-1].query_one(".tool-text").render())
        assert view.query_one(ThoughtView).markdown.source == "one two three"


async def test_terminals_and_session_updates_mount_together_and_stop_timers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#20: replaying terminals batches mounts, indexes terminal views, and stops timers."""
    state = SessionState("s", "/work")
    app = ConversationApp()
    async with app.run_test() as pilot:
        view = app.query_one(ConversationView)
        view.show(state)
        mounts: list[str] = []
        for name in ("mount", "mount_all"):
            method = getattr(view, name)

            def counting(*args: object, _method: Callable[..., object] = method, **kwargs: object):
                mounts.append("mount")
                return _method(*args, **kwargs)

            monkeypatch.setattr(view, name, counting)

        for index in range(50):
            tid = f"term-{index}"
            view.push(
                state.apply(
                    TerminalUpdate(
                        terminal_id=tid,
                        command=f"echo {index}",
                        exit_status=TerminalExitStatus(exit_code=0),
                    )
                )
            )
            view.push(
                state.apply(
                    TerminalOutputChunk(
                        terminal_id=tid,
                        data=base64.b64encode(f"out {index}\n".encode()).decode(),
                    )
                )
            )
            view.push(
                state.apply(
                    ToolCallSessionUpdate(
                        tool_call_id=f"tc-{index}",
                        title=f"Run {index}",
                        kind="execute",
                        status="completed",
                        content=[Terminal(terminal_id=tid)],
                    )
                )
            )
            view.push(state.apply(CursorUpdate(cursor_id=f"c-{index}")))

        await wait_for(lambda: view._queue.empty() and len(view.query(TerminalView)) == 50)
        await pilot.pause(0.15)
        assert len(mounts) <= 2
        terminals = list(view.query(TerminalView))
        assert all(tv._timer is None for tv in terminals)
        assert "out 49" in str(terminals[-1].query_one("#terminal-text").render())

        # Live terminal still refreshes via indexed lookup and stops timer upon exit
        view.push(state.apply(TerminalUpdate(terminal_id="live", command="watch")))
        view.push(
            state.apply(
                ToolCallSessionUpdate(
                    tool_call_id="tc-live",
                    title="Live",
                    kind="execute",
                    status="in_progress",
                    content=[Terminal(terminal_id="live")],
                )
            )
        )
        await wait_for(lambda: len(view.query(TerminalView)) == 51)
        live_view = next(tv for tv in view.query(TerminalView) if tv.terminal.terminal_id == "live")
        await wait_for(lambda: live_view._timer is not None)
        view.push(
            state.apply(
                TerminalOutputChunk(
                    terminal_id="live", data=base64.b64encode(b"streamed line\n").decode()
                )
            )
        )
        view.push(
            state.apply(
                TerminalUpdate(terminal_id="live", exit_status=TerminalExitStatus(exit_code=0))
            )
        )
        await wait_for(
            lambda: "streamed line" in str(live_view.query_one("#terminal-text").render())
        )
        await wait_for(lambda: live_view._timer is None)


async def test_clear_view_during_streaming_keeps_current_answer() -> None:
    """#54: /acptui:clear while the agent is streaming keeps showing the rest of the answer."""
    state = SessionState("s", "/work")
    app = ConversationApp()
    async with app.run_test() as pilot:
        view = app.query_one(ConversationView)
        view.show(state)
        view.push(state.apply(RunningStateSessionUpdate()))
        view.push(
            state.apply(AgentMessageChunk(message_id="m1", content=TextContent(text="part1 ")))
        )
        await wait_for(lambda: view._queue.empty() and len(view.query(AgentMessageView)) == 1)
        view.clear_view()
        view.push(
            state.apply(AgentMessageChunk(message_id="m1", content=TextContent(text="part2")))
        )
        await wait_for(
            lambda: (
                view._queue.empty()
                and len(view.query(AgentMessageView)) == 1
                and "part2" in view.query_one(AgentMessageView).source
            )
        )
        await pilot.pause()
        assert view.query_one(AgentMessageView).source == "part1 part2"


async def test_show_finishes_thoughts_for_idle_session_only() -> None:
    """#49: showing an idle session finishes its ThoughtViews; a running one stays 'Thinking…'."""
    idle_state = SessionState("idle", "/work")
    idle_state.apply(AgentThoughtChunk(message_id="t1", content=TextContent(text="done")))
    running_state = SessionState("run", "/work")
    running_state.apply(RunningStateSessionUpdate())
    running_state.apply(AgentThoughtChunk(message_id="t2", content=TextContent(text="working")))

    app = ConversationApp()
    async with app.run_test() as pilot:
        view = app.query_one(ConversationView)
        view.show(idle_state)
        await wait_for(lambda: view._queue.empty() and len(view.query(ThoughtView)) == 1)
        await pilot.pause()
        assert view.query_one(ThoughtView).title == "Thought"

        view.show(running_state)
        await wait_for(
            lambda: (
                view._queue.empty()
                and len(view.query(ThoughtView)) == 1
                and view.query_one(ThoughtView).markdown.source == "working"
            )
        )
        await pilot.pause()
        assert view.query_one(ThoughtView).title == "Thinking…"
