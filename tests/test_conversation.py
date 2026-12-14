"""ConversationView: rendering bursts of changes."""

from typing import TYPE_CHECKING

from aclientp.schema.v2 import (
    AgentThoughtChunk,
    Content,
    TextContent,
    ToolCallSessionUpdate,
)
from textual.app import App, ComposeResult

from acptui.protocol.state import SessionState
from acptui.ui.agent_log import AgentLog
from acptui.ui.widgets.blocks import ThoughtView, ToolCallView
from acptui.ui.widgets.conversation import ConversationView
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
