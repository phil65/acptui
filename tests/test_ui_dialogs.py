"""Regression tests for dialog layout (#39), empty session pages (#55), and test_v2 (#56)."""

import sys
import time
from typing import TYPE_CHECKING

from aclientp.exceptions import RequestError
from aclientp.schema.v2 import (
    ElicitationSchema,
    FormElicitationRequest,
    ListSessionsResponse,
    SessionInfo,
    StringPropertySchema,
)
from textual.containers import VerticalScroll
from textual.widgets import OptionList

from acptui.config import AgentSpec, Settings
from acptui.ui.app import AcpTui
from acptui.ui.screens.agent import AgentDetailsScreen
from acptui.ui.screens.dialogs import HelpScreen, SessionListScreen
from acptui.ui.screens.elicitation import FormElicitationScreen
from acptui.ui.screens.settings import SettingsScreen
from tests.test_app import connected, until


if TYPE_CHECKING:
    from pathlib import Path

    import pytest


async def test_form_elicitation_keeps_buttons_visible_at_80x24(workdir: Path) -> None:
    """#39: a form with many fields stays scrollable and keeps Submit/Decline/Cancel visible."""
    props = {f"field_{i}": StringPropertySchema(title=f"Field {i}") for i in range(12)}
    request = FormElicitationRequest(
        session_id="s1",
        message="Fill in the fields",
        requested_schema=ElicitationSchema(properties=props),
    )
    app = AcpTui(Settings(), workdir)
    async with app.run_test(size=(80, 24)) as pilot:
        screen = FormElicitationScreen(request)
        app.push_screen(screen)
        await pilot.pause(0.1)
        dialog = screen.query_one("#dialog")
        buttons = screen.query_one("#buttons")
        assert buttons.region.height >= 1
        assert buttons.region.bottom <= dialog.region.bottom


async def test_settings_list_and_hint_fit_at_80x24(workdir: Path) -> None:
    """#39: list dialogs keep their OptionList and bottom hint inside the frame at 80x24."""
    app = AcpTui(Settings(), workdir)
    async with app.run_test(size=(80, 24)) as pilot:
        screen = SettingsScreen(Settings(), workdir / "config.toml", sorted(app.available_themes))
        app.push_screen(screen)
        await pilot.pause(0.1)
        dialog = screen.query_one("#dialog")
        hint = screen.query_one("#dialog-hint")
        options = screen.query_one(OptionList)
        assert options.region.bottom <= dialog.region.bottom
        assert hint.region.bottom <= dialog.region.bottom


async def test_help_screen_can_be_scrolled_to_the_end(workdir: Path) -> None:
    """#39: HelpScreen scrolls so sections past row 40 are reachable."""
    app = AcpTui(Settings(), workdir)
    async with app.run_test(size=(80, 24)) as pilot:
        screen = HelpScreen()
        app.push_screen(screen)
        await pilot.pause(0.1)
        scroller = screen.query_one("#help-scroll", VerticalScroll)
        assert scroller.max_scroll_y > 0
        await pilot.press("end")
        await pilot.pause(0.1)
        assert scroller.scroll_y > 0


async def test_session_list_skips_empty_first_page_with_cursor(
    demo_spec: AgentSpec, workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#55: an empty first page with nextCursor loads subsequent pages until sessions appear."""
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=(100, 30)) as pilot:
        screen = await connected(pilot, app)
        assert screen.connection is not None

        pages = {
            None: ListSessionsResponse(sessions=[], next_cursor="page-2"),
            "page-2": ListSessionsResponse(
                sessions=[SessionInfo(session_id="s-from-page-2", cwd=str(workdir), title="Found")],
                next_cursor=None,
            ),
        }

        async def fake_list(cursor: str | None = None, *, archived: str | None = None):
            return pages[cursor]

        monkeypatch.setattr(screen.connection, "list_sessions", fake_list)
        listing = SessionListScreen(screen.connection)
        app.push_screen(listing)
        await until(pilot, lambda: "s-from-page-2" in listing.sessions)
        assert listing.query_one("#sessions", OptionList).option_count == 1


async def test_session_list_can_load_a_page_again_after_an_error(
    demo_spec: AgentSpec, workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=(100, 30)) as pilot:
        screen = await connected(pilot, app)
        assert screen.connection is not None
        answers = [
            ListSessionsResponse(
                sessions=[SessionInfo(session_id="s-1", cwd=str(workdir))], next_cursor="page-2"
            ),
            RequestError(-32603, "try again"),
            ListSessionsResponse(sessions=[SessionInfo(session_id="s-2", cwd=str(workdir))]),
        ]

        async def fake_list(cursor: str | None = None, *, archived: str | None = None):
            if isinstance(answer := answers.pop(0), RequestError):
                raise answer
            return answer

        monkeypatch.setattr(screen.connection, "list_sessions", fake_list)
        listing = SessionListScreen(screen.connection)
        app.push_screen(listing)

        def listed() -> list[str | None]:
            return [option.id for option in listing.query_one("#sessions", OptionList).options]

        await until(pilot, lambda: listing.is_mounted and listed() == ["s:s-1", "more"])
        await pilot.press("down", "enter")
        await until(pilot, lambda: len(answers) == 1 and listed() == ["s:s-1", "more"])
        await pilot.press("end", "enter")
        await until(pilot, lambda: listed() == ["s:s-1", "s:s-2"])


async def test_agent_details_test_v2_does_not_block_escape(workdir: Path) -> None:
    """#56: Test v2 runs in a worker so escape closes the screen immediately."""
    silent = AgentSpec(
        id="silent",
        name="Silent agent",
        command=(sys.executable, "-c", "import time; time.sleep(60)"),
    )
    app = AcpTui(Settings(), workdir)
    async with app.run_test(size=(100, 30)) as pilot:
        details = AgentDetailsScreen(silent, workdir)
        app.push_screen(details)
        await pilot.pause(0.1)
        start = time.monotonic()
        await pilot.press("t")
        await pilot.pause(0.1)
        await pilot.press("escape")
        await until(pilot, lambda: not isinstance(app.screen, AgentDetailsScreen))
        assert time.monotonic() - start < 5.0
