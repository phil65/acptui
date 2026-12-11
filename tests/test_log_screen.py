"""The agent log screen: stderr and protocol traffic of the agent."""

from typing import TYPE_CHECKING

from textual.app import App
from textual.widgets import RichLog

from acptui.ui.agent_log import AgentLog
from acptui.ui.screens.log import LogScreen
from tests.helpers import wait_for


if TYPE_CHECKING:
    import pytest


async def test_a_stderr_flood_is_written_in_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    """A write per line kept the app busy for seconds while an agent flooded stderr."""
    log = AgentLog()
    log.add("stderr", "before")
    screen = LogScreen(log)
    app = App[None]()
    async with app.run_test() as pilot:
        await app.push_screen(screen)
        view = screen.query_one(RichLog)
        writes: list[object] = []
        write = view.write

        def counting(content: object) -> RichLog:
            writes.append(content)
            return write(content)

        monkeypatch.setattr(view, "write", counting)
        for index in range(2000):
            log.add("stderr", f"line {index}")
        log.add("outgoing", '{"jsonrpc": "2.0"}')  # traffic: hidden
        await wait_for(lambda: bool(view.lines) and "line 1999" in view.lines[-1].text)
        await pilot.pause()
        assert len(writes) <= 2
        assert len(view.lines) == 2001
        assert "jsonrpc" not in "".join(strip.text for strip in view.lines)

        await pilot.press("t")  # protocol traffic: shown
        await wait_for(lambda: "jsonrpc" in view.lines[-1].text)
