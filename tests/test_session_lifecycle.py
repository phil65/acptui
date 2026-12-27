"""Regression tests for session & subagent lifecycle (#22, #23, #26, #41, #43, #48)."""

import asyncio
from contextlib import nullcontext
from typing import TYPE_CHECKING

from aclientp.exceptions import RequestError
from aclientp.schema.v2 import (
    AgentMessageChunk,
    AgentThoughtChunk,
    AuthMethodTerminal,
    IdleStateSessionUpdate,
    PromptSuggestion,
    PromptSuggestionsUpdate,
    RunningStateSessionUpdate,
    SessionCancelCapabilities,
    SessionInfoUpdate,
    SubagentSessionCapabilities,
    SubagentUpdate,
    Terminal,
    TerminalCancelCapabilities,
    TerminalCapabilities,
    TerminalUpdate,
    TextContent,
    ToolCallCancelCapabilities,
    ToolCallCapabilities,
    ToolCallSessionUpdate,
    UpdateSessionNotification,
)
from textual.app import SuspendNotSupported

from acptui.config import Settings
from acptui.ui.app import AcpTui
from acptui.ui.screens.session import SubagentScreen
from acptui.ui.widgets.blocks import SubagentView, ThoughtView, ToolCallView
from acptui.ui.widgets.terminal import TerminalView
from tests.test_app import SIZE, connected, until


if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from acptui.config import AgentSpec
    from acptui.protocol.connection import SessionSetup


async def test_subagent_screen_handles_tool_terminal_and_nested_subagent(
    demo_spec: AgentSpec, workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#22: cancel tool/terminal and open/cancel nested subagent inside SubagentScreen."""
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        assert screen.state is not None
        assert screen.connection is not None
        main_sid = screen.state.session_id

        calls: list[tuple[str, str, str]] = []

        async def fake_cancel_tool(sid: str, tcid: str) -> None:
            calls.append(("tool", sid, tcid))

        async def fake_cancel_term(sid: str, tid: str) -> None:
            calls.append(("term", sid, tid))

        async def fake_cancel_session(sid: str) -> None:
            calls.append(("cancel", sid, ""))

        monkeypatch.setattr(screen.connection, "cancel_tool_call", fake_cancel_tool)
        monkeypatch.setattr(screen.connection, "cancel_terminal", fake_cancel_term)
        monkeypatch.setattr(screen.connection, "cancel", fake_cancel_session)

        # Parent announces child subagent "sub-1"
        screen.session_update(
            UpdateSessionNotification(
                session_id=main_sid,
                update=SubagentUpdate(
                    session_id="sub-1",
                    title="Worker 1",
                    capabilities=SubagentSessionCapabilities(cancel=SessionCancelCapabilities()),
                ),
            )
        )
        # Child "sub-1" has a cancellable tool call, a cancellable terminal, and a nested subagent
        screen.session_update(
            UpdateSessionNotification(
                session_id="sub-1",
                update=TerminalUpdate(
                    terminal_id="term-sub",
                    command="sleep 10",
                    capabilities=TerminalCapabilities(cancel=TerminalCancelCapabilities()),
                ),
            )
        )
        screen.session_update(
            UpdateSessionNotification(
                session_id="sub-1",
                update=ToolCallSessionUpdate(
                    tool_call_id="tc-sub",
                    title="Sub tool",
                    kind="execute",
                    status="in_progress",
                    capabilities=ToolCallCapabilities(cancel=ToolCallCancelCapabilities()),
                    content=[Terminal(terminal_id="term-sub")],
                ),
            )
        )
        screen.session_update(
            UpdateSessionNotification(
                session_id="sub-1",
                update=SubagentUpdate(
                    session_id="sub-2",
                    title="Nested worker",
                    capabilities=SubagentSessionCapabilities(cancel=SessionCancelCapabilities()),
                ),
            )
        )
        screen.session_update(
            UpdateSessionNotification(
                session_id="sub-2",
                update=AgentMessageChunk(message_id="m-nested", content=TextContent(text="nested")),
            )
        )
        await until(pilot, lambda: bool(screen.query(SubagentView)))
        screen.query_one(SubagentView).post_message(SubagentView.Open("sub-1"))
        await until(pilot, lambda: isinstance(app.screen, SubagentScreen))
        sub1_screen = app.screen
        assert isinstance(sub1_screen, SubagentScreen)
        await until(
            pilot,
            lambda: (
                bool(sub1_screen.query(ToolCallView))
                and bool(sub1_screen.query(TerminalView))
                and bool(sub1_screen.query(SubagentView))
            ),
        )

        # 1) Cancel tool call from inside SubagentScreen
        sub1_screen.query_one(ToolCallView).post_message(ToolCallView.CancelRequested("tc-sub"))
        await until(pilot, lambda: ("tool", "sub-1", "tc-sub") in calls)

        # 2) Cancel terminal from inside SubagentScreen
        sub1_screen.query_one(TerminalView).post_message(TerminalView.CancelRequested("term-sub"))
        await until(pilot, lambda: ("term", "sub-1", "term-sub") in calls)

        # 3) Cancel nested subagent from inside SubagentScreen
        sub1_screen.query_one(SubagentView).post_message(SubagentView.CancelRequested("sub-2"))
        await until(pilot, lambda: ("cancel", "sub-2", "") in calls)

        # 4) Open nested subagent from inside SubagentScreen
        sub1_screen.query_one(SubagentView).post_message(SubagentView.Open("sub-2"))
        await until(
            pilot,
            lambda: (
                isinstance(app.screen, SubagentScreen) and app.screen.state.session_id == "sub-2"
            ),
        )


async def test_new_session_failure_keeps_old_session_open_and_retries_after_login(
    demo_spec: AgentSpec, workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#23: failed ctrl+n does not close old session, and login creates the wanted new session."""
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        assert screen.state is not None
        assert screen.connection is not None
        old_id = screen.state.session_id
        closed: list[str] = []
        orig_close = screen.connection.close_session
        orig_new = screen.connection.new_session

        async def track_close(sid: str) -> None:
            closed.append(sid)
            await orig_close(sid)

        fail_auth = True

        async def flaky_new(setup: SessionSetup | None = None):
            if fail_auth:
                raise RequestError(-32000, "Authentication required")
            return await orig_new(setup)

        monkeypatch.setattr(screen.connection, "close_session", track_close)
        monkeypatch.setattr(screen.connection, "new_session", flaky_new)

        await screen._new_session()
        assert closed == []
        assert screen.state is not None
        assert screen.state.session_id == old_id

        # Now login succeeds -> creates the new session and closes the old one
        fail_auth = False

        async def fake_login(method_id: str) -> None:
            return None

        monkeypatch.setattr(screen.connection, "login", fake_login)
        await screen.login("agent")
        assert screen.state is not None
        assert screen.state.session_id != old_id
        assert old_id in closed


async def test_new_session_failing_during_a_resume_goes_back_to_the_session_before(
    demo_spec: AgentSpec, workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``ctrl+n`` cancels the resume: its half-loaded session takes no prompts."""
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        assert screen.connection is not None
        before = screen.state

        async def slow_resume(session_id: str, *, setup: SessionSetup | None = None) -> None:
            await asyncio.sleep(60)

        async def refused_new(setup: SessionSetup | None = None) -> None:
            raise RequestError(-32603, "no more sessions")

        monkeypatch.setattr(screen.connection, "resume_session", slow_resume)
        monkeypatch.setattr(screen.connection, "new_session", refused_new)
        screen.run_worker(screen._resume("big"), group="session", exclusive=True)
        await until(pilot, lambda: screen.state is not None and screen.state.replaying)
        screen.action_new_session()
        await until(pilot, lambda: screen.state is before)


async def test_prompt_blocked_while_replaying(
    demo_spec: AgentSpec, workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#41: prompts submitted while state.replaying stay in the prompt and are not sent."""
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        assert screen.state is not None
        assert screen.connection is not None
        sent: list[str] = []

        async def track_prompt(sid: str, blocks: object, delivery: object = None):
            sent.append(sid)
            raise AssertionError("prompt must not be sent while replaying")

        monkeypatch.setattr(screen.connection, "prompt", track_prompt)
        screen.state.replaying = True
        screen.prompt.load_text("wait for replay")
        await pilot.press("enter")
        await pilot.pause(0.1)
        assert sent == []
        assert screen.prompt.text == "wait for replay"


async def test_resume_expired_login_and_restart_after_new_session(
    demo_spec: AgentSpec, workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#43: expired login on resume retries that resume after login; f5 drops stale resume_id."""
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        assert screen.state is not None
        assert screen.connection is not None
        target_id = screen.state.session_id

        # Simulate starting with --resume target_id that fails with -32000
        screen.resume_id = target_id
        screen._show_no_session()
        screen._last_shown = None

        resumed_calls: list[str] = []
        fail_auth = True
        orig_resume = screen.connection.resume_session

        async def flaky_resume(sid: str, setup: SessionSetup | None = None):
            resumed_calls.append(sid)
            if fail_auth:
                raise RequestError(-32000, "Authentication required")
            return await orig_resume(sid, setup=setup)

        monkeypatch.setattr(screen.connection, "resume_session", flaky_resume)
        await screen._resume(target_id)
        assert screen.state is None

        # After login, it resumes target_id (not a brand new session)
        fail_auth = False

        async def fake_login(method_id: str) -> None:
            return None

        monkeypatch.setattr(screen.connection, "login", fake_login)
        await screen.login("agent")
        assert resumed_calls == [target_id, target_id]
        assert screen.state is not None
        assert screen.state.session_id == target_id

        # Switching to a new session clears resume_id so restart (f5) won't jump back
        await screen._new_session()
        assert screen.state is not None
        assert screen.state.session_id != target_id
        assert screen.resume_id is None


async def test_refusing_resume_of_running_current_session_keeps_live_updates(
    demo_spec: AgentSpec, workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#48: resuming the currently running session does not drop its state or call resume."""
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        assert screen.state is not None
        assert screen.connection is not None
        sid = screen.state.session_id
        screen.session_update(
            UpdateSessionNotification(session_id=sid, update=RunningStateSessionUpdate())
        )
        assert screen.state.running
        called = False

        async def fail_if_called(session_id: str, setup: object = None):
            nonlocal called
            called = True
            raise RequestError(-32602, "already open")

        monkeypatch.setattr(screen.connection, "resume_session", fail_if_called)
        await screen._resume(sid)
        assert not called
        assert screen.state is not None
        assert screen.state.session_id == sid
        assert screen.state.running


async def test_terminal_login_checks_exit_code_and_suspend_error(
    demo_spec: AgentSpec, workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#26: terminal login reports non-zero exit code and handles SuspendNotSupported."""
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        method = AuthMethodTerminal(
            method_id="term-auth", name="Terminal login", args=["-c", "exit 1"]
        )
        notices: list[str] = []
        monkeypatch.setattr(screen, "notify", lambda msg, **kw: notices.append(str(msg)))

        # 1) SuspendNotSupported (browser / headless) does not crash or say "Logged in"
        def no_suspend():
            raise SuspendNotSupported

        monkeypatch.setattr(app, "suspend", no_suspend)
        assert screen.connection is not None
        monkeypatch.setattr(
            type(screen.connection), "auth_methods", property(lambda self: [method])
        )
        await screen.login("term-auth")
        assert not any("Logged in" in n for n in notices)
        assert any("Run in a terminal" in n for n in notices)

        # 2) Non-zero exit code does not say "Logged in"
        notices.clear()
        monkeypatch.setattr(app, "suspend", nullcontext)

        class FakeProc:
            async def wait(self) -> int:
                return 1

        async def fake_exec(*args: object, **kwargs: object) -> FakeProc:
            return FakeProc()

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
        await screen.login("term-auth")
        assert not any("Logged in" in n for n in notices)
        assert any("exit code 1" in n for n in notices)


async def test_switching_session_resets_title_suggestion_and_thoughts(
    demo_spec: AgentSpec, workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#49: switching/renaming/resuming/forking updates terminal title, suggestions, thoughts."""
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        assert screen.state is not None
        assert screen.connection is not None
        first_sid = screen.state.session_id

        # Initial session sets the terminal title
        await until(pilot, lambda: app._terminal_title == "acptui · Demo agent")

        # Title, suggestion, and a completed thought in session 1
        screen.session_update(
            UpdateSessionNotification(
                session_id=first_sid, update=SessionInfoUpdate(title="First title")
            )
        )
        screen.session_update(
            UpdateSessionNotification(
                session_id=first_sid,
                update=PromptSuggestionsUpdate(
                    suggestions=[PromptSuggestion(prompt=[TextContent(text="run the tests")])]
                ),
            )
        )
        screen.session_update(
            UpdateSessionNotification(session_id=first_sid, update=RunningStateSessionUpdate())
        )
        screen.session_update(
            UpdateSessionNotification(
                session_id=first_sid,
                update=AgentThoughtChunk(message_id="t1", content=TextContent(text="hmm")),
            )
        )
        screen.session_update(
            UpdateSessionNotification(
                session_id=first_sid, update=IdleStateSessionUpdate(stop_reason="end_turn")
            )
        )
        await until(pilot, lambda: app._terminal_title == "acptui · Demo agent · First title")
        await until(pilot, lambda: screen.prompt.suggestion == "run the tests")
        await until(
            pilot,
            lambda: (
                bool(screen.query(ThoughtView)) and screen.query_one(ThoughtView).title == "Thought"
            ),
        )

        # Rename updates the terminal title
        await screen._rename(screen.state, "Renamed")
        await until(pilot, lambda: app._terminal_title == "acptui · Demo agent · Renamed")

        # Refused resume restores the previous session with finished ThoughtView title
        orig_resume = screen.connection.resume_session

        async def refuse_resume(session_id: str, setup: SessionSetup | None = None):
            raise RequestError(-32603, "cannot load")

        monkeypatch.setattr(screen.connection, "resume_session", refuse_resume)
        await screen._resume("missing-session")
        await until(
            pilot, lambda: screen.state is not None and screen.state.session_id == first_sid
        )
        await until(
            pilot,
            lambda: (
                bool(screen.query(ThoughtView)) and screen.query_one(ThoughtView).title == "Thought"
            ),
        )
        assert app._terminal_title == "acptui · Demo agent · Renamed"
        monkeypatch.setattr(screen.connection, "resume_session", orig_resume)

        # Forking shows finished thoughts as "Thought" and clears old title & suggestion
        await screen._fork(screen.state, None)
        await until(
            pilot, lambda: screen.state is not None and screen.state.session_id != first_sid
        )
        await until(pilot, lambda: app._terminal_title == "acptui · Demo agent")
        assert screen.prompt.suggestion == ""
        await until(
            pilot,
            lambda: (
                bool(screen.query(ThoughtView)) and screen.query_one(ThoughtView).title == "Thought"
            ),
        )

        # New session (ctrl+n) clears suggestion and resets terminal title
        assert screen.state is not None
        screen.session_update(
            UpdateSessionNotification(
                session_id=screen.state.session_id,
                update=PromptSuggestionsUpdate(
                    suggestions=[PromptSuggestion(prompt=[TextContent(text="stale suggestion")])]
                ),
            )
        )
        await until(pilot, lambda: screen.prompt.suggestion == "stale suggestion")
        await screen._rename(screen.state, "Fork title")
        await until(pilot, lambda: app._terminal_title == "acptui · Demo agent · Fork title")

        await screen._new_session()
        await until(pilot, lambda: app._terminal_title == "acptui · Demo agent")
        assert screen.prompt.suggestion == ""

        # Resuming with a title supplied only by the session list updates the terminal title
        await screen._resume(first_sid, title="List title")
        await until(pilot, lambda: app._terminal_title == "acptui · Demo agent · List title")
