"""Recent sessions across agents, resumed from the picker."""

import asyncio
from typing import TYPE_CHECKING

from aclientp import RequestError
from aclientp.schema.v2 import ResumeSessionResponse
import pytest

from acptui.config import Settings
from acptui.recent import RecentSession, RecentSessions
from acptui.ui.app import AcpTui
from acptui.ui.screens.dialogs import RecentSessionsScreen, time_ago
from acptui.ui.screens.picker import AgentPicker
from acptui.ui.screens.session import ErrorPanel
from acptui.ui.widgets.blocks import AgentMessageView, UserMessageView
from tests.test_app import SIZE, connected, send, session, stop_reason, until


if TYPE_CHECKING:
    from pathlib import Path

    from acptui.config import AgentSpec
    from acptui.ui.screens.session import SessionScreen


def test_time_ago() -> None:
    assert time_ago(100, now=130) == "just now"
    assert time_ago(0, now=300) == "5 min ago"
    assert time_ago(0, now=7300) == "2 h ago"
    assert time_ago(0, now=3 * 86400) == "3 days ago"


def test_the_latest_entry_of_a_session_wins(tmp_path: Path) -> None:
    recent = RecentSessions(tmp_path / "sessions.jsonl")
    base = RecentSession("demo", "Demo", (), None, "s1", "/work")
    recent.record(base)
    recent.record(RecentSession("codex", "Codex", ("codex-acp",), None, "s2", "/other"))
    recent.record(RecentSession("demo", "Demo", (), None, "s1", "/work", title="Named"))
    recent.record(base)  # without a title: the known title stays
    sessions = recent.load()
    assert [s.session_id for s in sessions] == ["s1", "s2"]
    assert sessions[0].title == "Named"
    assert sessions[1].command == ("codex-acp",)


def test_the_file_is_trimmed_to_the_newest_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from acptui import recent as recent_module

    monkeypatch.setattr(recent_module, "MAX_SESSIONS", 2)
    path = tmp_path / "sessions.jsonl"
    recent = RecentSessions(path)
    for index in range(9):  # trimmed once the file has more than 4 * MAX_SESSIONS lines
        recent.record(RecentSession("demo", "Demo", (), None, f"s{index}", "/work"))
    assert [s.session_id for s in recent.load()] == ["s8", "s7"]
    assert len(path.read_text(encoding="utf-8").splitlines()) == 2


async def test_resume_a_recent_session_from_the_picker(demo_spec: AgentSpec, workdir: Path) -> None:
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        await send(pilot, "/acptui:rename Remembered")
        await until(pilot, lambda: screen.state is not None and screen.state.title == "Remembered")
        assert screen.state is not None
        session_id = screen.state.session_id
        await send(pilot, "/echo hi")
        await until(pilot, lambda: stop_reason(screen) == "end_turn")
        await app.action_quit()

    again = AcpTui(Settings(), workdir)
    async with again.run_test(size=SIZE) as pilot:
        assert isinstance(again.screen, AgentPicker)
        await pilot.press("r")
        assert isinstance(again.screen, RecentSessionsScreen)
        assert "Remembered" in again.screen_text()
        assert "Demo agent" in again.screen_text()
        await pilot.press("enter")
        await until(pilot, lambda: len(again.tabs) == 1)
        tab = next(iter(again.tabs.values()))
        assert tab.resume_id == session_id
        assert tab.cwd == workdir
        await again.action_quit()

    off = AcpTui(Settings(history=False), workdir, demo_spec)
    async with off.run_test(size=SIZE) as pilot:
        await connected(pilot, off)
        assert next(iter(off.tabs.values())).recent is None


def panels(screen: SessionScreen) -> str:
    return "\n".join(str(panel.render()) for panel in screen.query(ErrorPanel))


async def test_a_failed_resume_keeps_the_session(demo_spec: AgentSpec, workdir: Path) -> None:
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        await send(pilot, "/echo one")
        await until(pilot, lambda: stop_reason(screen) == "end_turn")
        await until(pilot, lambda: len(screen.query(AgentMessageView)) == 1)
        state = screen.state
        assert state is not None
        for session_id in ("gone", state.session_id):  # the open session, too
            connection = screen._connection()

            async def fail(*_: object, **__: object) -> ResumeSessionResponse:
                await pilot.pause()  # the empty session is shown
                raise RequestError(-32603, f"no session {session_id}")  # noqa: B023

            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(connection, "resume_session", fail)
                await screen._resume(session_id)
            assert screen.state is state
            assert screen.sessions == {state.session_id: state}
            assert screen.status.state is state
            await until(pilot, lambda: f"no session {session_id}" in panels(screen))  # noqa: B023
            await until(pilot, lambda: len(screen.query(AgentMessageView)) == 1)
            assert isinstance(screen.conversation.children[-1], ErrorPanel)
            assert "/echo one" in str(screen.query_one(UserMessageView).render())

        await send(pilot, "/echo two")  # to the session shown
        await until(pilot, lambda: len(screen.query(AgentMessageView)) == 2)
        assert len(screen.query(UserMessageView)) == 2
        assert [s.session_id for s in RecentSessions().load()] == [state.session_id]


async def test_a_failed_resume_at_the_start_leaves_no_session(
    demo_spec: AgentSpec, workdir: Path
) -> None:
    app = AcpTui(Settings(), workdir, demo_spec, resume_id="gone")
    async with app.run_test(size=SIZE) as pilot:
        screen = session(app)
        await until(pilot, lambda: "Could not resume the session" in panels(screen))
        assert screen.state is None
        assert not screen.sessions
        assert not RecentSessions().load()
        await pilot.press("ctrl+n")
        await until(pilot, lambda: screen.state is not None)
        await send(pilot, "/echo hello")
        await until(pilot, lambda: stop_reason(screen) == "end_turn")


async def test_a_late_refusal_keeps_the_new_session(demo_spec: AgentSpec, workdir: Path) -> None:
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        screen._show_no_session()  # as at the start with --resume
        screen.sessions.clear()
        screen._last_shown = None
        waiting, answer = asyncio.Event(), asyncio.Event()

        async def refuse_late(*_: object, **__: object) -> ResumeSessionResponse:
            waiting.set()
            await answer.wait()
            raise RequestError(-32603, "no session slow")

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(screen._connection(), "resume_session", refuse_late)
            screen.spawn(screen._resume("slow"))
            await waiting.wait()
            await pilot.press("ctrl+n")
            await until(pilot, lambda: screen.state is not None and not screen.state.replaying)
            await send(pilot, "/echo one")
            await until(pilot, lambda: stop_reason(screen) == "end_turn")
            state = screen.state
            answer.set()
            await until(pilot, lambda: "no session slow" in panels(screen))
        assert state is not None
        assert screen.state is state
        assert screen.sessions == {state.session_id: state}
        await until(pilot, lambda: len(screen.query(AgentMessageView)) == 1)
        await send(pilot, "/echo two")
        await until(pilot, lambda: len(screen.query(AgentMessageView)) == 2)


async def test_a_refused_second_resume(demo_spec: AgentSpec, workdir: Path) -> None:
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        first = screen.state
        assert first is not None
        waiting, answer = asyncio.Event(), asyncio.Event()

        async def resume(session_id: str, **_: object) -> ResumeSessionResponse:
            if session_id == "bad":
                raise RequestError(-32603, "no session bad")
            waiting.set()
            await answer.wait()
            return ResumeSessionResponse()

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(screen._connection(), "resume_session", resume)
            screen.spawn(screen._resume("slow"))
            await waiting.wait()
            await screen._resume("bad")
            assert screen.state is first  # not the one that still waits
            assert [s.session_id for s in RecentSessions().load()] == [first.session_id]

            screen._show_no_session()  # as at the start with --resume
            answer.set()
            await until(pilot, lambda: screen.state is not None)
            assert screen.state is screen.sessions["slow"]
            assert not screen.state.replaying
