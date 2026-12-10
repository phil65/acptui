"""Agent dialogs (permission, elicitation): one per tab at a time, each request answered once.

The requests go straight to the session screen's ``AgentEvents`` methods, as the
connection does; cancelling the task is what the connection does on ``$/cancel_request``.
"""

import asyncio
from typing import TYPE_CHECKING

from aclientp.schema.v2 import (
    AcceptElicitationResponse,
    CommandPermissionSubject,
    PermissionOption,
    RequestPermissionRequest,
    SelectedPermissionOutcome,
    UrlElicitationRequest,
)

from acptui.config import Settings
from acptui.ui.app import AcpTui
from acptui.ui.screens.elicitation import UrlElicitationScreen
from acptui.ui.screens.permission import PermissionScreen, cancelled
from tests.test_app import SIZE, until


if TYPE_CHECKING:
    from collections.abc import Coroutine
    from pathlib import Path

    from aclientp.schema.v2 import CreateElicitationResponse, RequestPermissionResponse
    from textual.pilot import Pilot

    from acptui.config import AgentSpec
    from acptui.ui.screens.session import SessionScreen


def permission(screen: SessionScreen, command: str) -> RequestPermissionRequest:
    """A permission request of the screen's session to run ``command``."""
    assert screen.state is not None
    return RequestPermissionRequest(
        session_id=screen.state.session_id,
        title=f"Run {command}?",
        subject=CommandPermissionSubject(command=command, cwd=str(screen.cwd)),
        options=[
            PermissionOption(option_id=f"yes-{command}", name="Run", kind="allow_once"),
            PermissionOption(option_id=f"no-{command}", name="Skip", kind="reject_once"),
        ],
    )


def ask(screen: SessionScreen, command: str) -> asyncio.Task[RequestPermissionResponse]:
    """The agent asks for permission (as the connection's request handler)."""
    return start(screen.request_permission(permission(screen, command)))


def start[T](coroutine: Coroutine[object, object, T]) -> asyncio.Task[T]:
    return asyncio.create_task(coroutine)


def chosen(response: RequestPermissionResponse) -> str:
    outcome = response.outcome
    return outcome.option_id if isinstance(outcome, SelectedPermissionOutcome) else "cancelled"


async def ready(pilot: Pilot[None], screen: SessionScreen) -> None:
    await until(pilot, lambda: screen.state is not None and screen.connected)


def showing(app: AcpTui, command: str) -> bool:
    """Whether the dialog shown asks to run ``command``."""
    screen = app.screen
    return isinstance(screen, PermissionScreen) and screen.request.title == f"Run {command}?"


async def test_dialogs_of_one_tab_are_shown_one_at_a_time(
    demo_spec: AgentSpec, workdir: Path
) -> None:
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = app.tabs["session-1"]
        await ready(pilot, screen)
        first = ask(screen, "a")
        await until(pilot, lambda: showing(app, "a"))
        second = ask(screen, "b")
        await pilot.pause(0.1)
        assert showing(app, "a")  # the second one waits for the first
        await pilot.press("1")
        assert chosen(await first) == "yes-a"
        await until(pilot, lambda: showing(app, "b"))
        await pilot.press("2")
        assert chosen(await second) == "no-b"
        await until(pilot, lambda: app.screen is screen)
        assert not screen.waiting


async def test_withdrawing_a_request_closes_its_own_dialog(
    demo_spec: AgentSpec, workdir: Path
) -> None:
    """The agent withdraws the first request while a second one waits: the second stays."""
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = app.tabs["session-1"]
        await ready(pilot, screen)
        first = ask(screen, "a")
        await until(pilot, lambda: showing(app, "a"))
        second = ask(screen, "b")
        await until(pilot, lambda: len(screen._dialogs) == 2)
        first.cancel()  # $/cancel_request
        await until(pilot, lambda: showing(app, "b"))
        assert first.cancelled()
        await pilot.press("1")
        assert chosen(await asyncio.wait_for(second, 5)) == "yes-b"
        await until(pilot, lambda: app.screen is screen)


async def test_completing_a_url_elicitation_under_a_permission_request(
    demo_spec: AgentSpec, workdir: Path
) -> None:
    """The agent completes a URL elicitation while a permission request waits."""
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = app.tabs["session-1"]
        await ready(pilot, screen)
        assert screen.state is not None
        url = UrlElicitationRequest(
            message="Sign in",
            session_id=screen.state.session_id,
            elicitation_id="e1",
            url="https://example.com",
        )
        elicitation: asyncio.Task[CreateElicitationResponse] = start(screen.create_elicitation(url))
        await until(pilot, lambda: isinstance(app.screen, UrlElicitationScreen))
        question = ask(screen, "a")
        await until(pilot, lambda: len(screen._dialogs) == 2)
        screen._url_elicitations["e1"].complete()  # complete_elicitation from the agent
        assert await asyncio.wait_for(elicitation, 5) == AcceptElicitationResponse()
        await until(pilot, lambda: showing(app, "a"))
        await pilot.press("1")
        assert chosen(await asyncio.wait_for(question, 5)) == "yes-a"


async def test_withdrawing_the_dialog_of_a_background_tab(
    demo_spec: AgentSpec, workdir: Path
) -> None:
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        first = app.tabs["session-1"]
        await ready(pilot, first)
        question = ask(first, "a")
        await until(pilot, lambda: showing(app, "a"))
        second = app.open_tab(demo_spec)
        await ready(pilot, second)
        question.cancel()
        await pilot.pause(0.2)
        assert question.cancelled()
        assert app.screen is second
        assert app.return_code is None
        assert not first.waiting
        app.switch_tab("session-1")
        await until(pilot, lambda: app.screen is first)  # the closed dialog is gone
        assert app.return_code is None


async def test_a_background_dialog_waits_for_its_tab(demo_spec: AgentSpec, workdir: Path) -> None:
    """Another tab's dialog is never shown over the current tab."""
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        first = app.tabs["session-1"]
        await ready(pilot, first)
        second = app.open_tab(demo_spec)
        await ready(pilot, second)
        question = ask(first, "a")
        await until(pilot, lambda: first.waiting)
        await pilot.pause(0.1)
        assert app.screen is second
        assert first.tab_state == "waiting"
        app.switch_tab("session-1")
        await until(pilot, lambda: showing(app, "a"))
        app.switch_tab("session-2")
        await until(pilot, lambda: app.screen is second)
        app.switch_tab("session-1")
        await until(pilot, lambda: showing(app, "a"))
        await pilot.press("1")
        assert chosen(await asyncio.wait_for(question, 5)) == "yes-a"


async def test_closing_a_background_tab_answers_its_dialogs(
    demo_spec: AgentSpec, workdir: Path
) -> None:
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        first = app.tabs["session-1"]
        await ready(pilot, first)
        shown = ask(first, "a")
        await until(pilot, lambda: showing(app, "a"))
        queued = ask(first, "b")
        await until(pilot, lambda: len(first._dialogs) == 2)
        second = app.open_tab(demo_spec)
        await ready(pilot, second)
        await app.close_tab("session-1")
        assert await asyncio.wait_for(shown, 5) == cancelled()
        assert await asyncio.wait_for(queued, 5) == cancelled()
        await pilot.pause(0.1)
        assert app.screen is second
        assert app.return_code is None


async def test_agent_exit_answers_and_closes_its_dialogs(
    demo_spec: AgentSpec, workdir: Path
) -> None:
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = app.tabs["session-1"]
        await ready(pilot, screen)
        shown = ask(screen, "a")
        await until(pilot, lambda: showing(app, "a"))
        queued = ask(screen, "b")
        await until(pilot, lambda: len(screen._dialogs) == 2)
        connection = screen.connection
        assert connection is not None
        screen.workers.cancel_group(screen, "agent")  # the connection ends
        assert await asyncio.wait_for(shown, 5) == cancelled()
        assert await asyncio.wait_for(queued, 5) == cancelled()
        await until(pilot, lambda: app.screen is screen)
        await pilot.pause(0.2)
        assert app.screen is screen  # the queued dialog is not shown
        assert not screen.waiting


async def test_quit_with_dialogs_in_several_tabs(demo_spec: AgentSpec, workdir: Path) -> None:
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        first = app.tabs["session-1"]
        await ready(pilot, first)
        questions = [ask(first, "a")]
        await until(pilot, lambda: showing(app, "a"))
        questions.append(ask(first, "b"))
        second = app.open_tab(demo_spec)
        await ready(pilot, second)
        questions.append(ask(second, "c"))
        await until(pilot, lambda: showing(app, "c"))
        await pilot.press("ctrl+q")
        results = await asyncio.wait_for(asyncio.gather(*questions), 5)
    assert results == [cancelled()] * 3
    assert app.return_code == 0
