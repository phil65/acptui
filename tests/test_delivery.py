"""Prompt delivery (steer / queue, upstream RFD #1261): state, wire and UI."""

import asyncio
from typing import TYPE_CHECKING

from aclientp.exceptions import RequestError
from aclientp.schema.v2 import OVERLOADED, TextContent, UserMessage, UserMessageChunk
import pytest

from acptui.config import Settings
from acptui.protocol.connection import AgentConnection
from acptui.protocol.state import EntryAdded, MessageEntry, SessionChanged, SessionState
from acptui.ui.app import AcpTui
from acptui.ui.widgets.blocks import NoticeView, UserMessageView
from tests.helpers import RecordingEvents, wait_for
from tests.test_app import SIZE, connected, send, until


if TYPE_CHECKING:
    from pathlib import Path

    from acptui.config import AgentSpec


def _text(text: str) -> list[TextContent]:
    return [TextContent(text=text)]


def _user_texts(state: SessionState) -> list[str]:
    return [e.text for e in state.entries if isinstance(e, MessageEntry) and e.role == "user"]


# --- State ---------------------------------------------------------------------------


def test_pending_message_joins_the_timeline_when_acknowledged() -> None:
    state = SessionState("s1", "/work")
    entry, changes = state.add_pending_user_message(_text("use retry.rs"), "steer")
    assert changes == [SessionChanged("pending")]
    assert state.pending == [entry]
    assert entry not in state.entries

    changes = state.acknowledge_user_message(entry, "m1")
    assert changes == [EntryAdded(entry), SessionChanged("pending")]
    assert state.entries == [entry]
    assert not state.pending
    # The agent's user_message afterwards updates the same entry
    changes = state.apply(UserMessage(message_id="m1", content=_text("use retry.rs")))
    assert len(state.entries) == 1


def test_user_message_before_the_response_adopts_the_pending_message_by_text() -> None:
    state = SessionState("s1", "/work")
    queued, _ = state.add_pending_user_message(_text("then run the tests"), "queue")
    steer, _ = state.add_pending_user_message(_text("wrong file"), "steer")

    # The steer overtakes the queued message: matched by its text (so far), not its age
    changes = state.apply(UserMessageChunk(message_id="m1", content=TextContent(text="wrong")))
    assert EntryAdded(steer) in changes
    assert SessionChanged("pending") in changes
    assert state.pending == [queued]
    assert steer.message_id == "m1"
    assert state.acknowledge_user_message(steer, "m1") == []
    state.apply(UserMessageChunk(message_id="m1", content=TextContent(text=" file")))

    state.apply(UserMessage(message_id="m2", content=_text("then run the tests")))
    assert queued.message_id == "m2"
    assert _user_texts(state) == ["wrong file", "then run the tests"]


def test_another_clients_message_does_not_adopt_a_pending_one() -> None:
    state = SessionState("s1", "/work")
    queued, _ = state.add_pending_user_message(_text("later"), "queue")
    changes = state.apply(UserMessage(message_id="x", content=_text("from elsewhere")))
    assert SessionChanged("pending") not in changes
    assert state.pending == [queued]
    assert _user_texts(state) == ["from elsewhere"]


def test_withdraw_pending() -> None:
    state = SessionState("s1", "/work")
    entry, _ = state.add_pending_user_message(_text("never mind"), "queue")
    assert state.withdraw_pending(entry) == [SessionChanged("pending")]
    assert state.withdraw_pending(entry) == []
    assert not state.pending
    assert not state.entries


# --- Wire (the demo agent) -----------------------------------------------------------


async def test_steer_queue_and_withdraw(demo_spec: AgentSpec, workdir: Path) -> None:
    events = RecordingEvents()
    connection = AgentConnection(demo_spec, events, workdir)
    async with connection.open():
        assert connection.deliveries == {"steer", "queue"}
        session = await connection.new_session()
        sid = session.session_id
        state = events.track(sid, str(workdir))
        await connection.prompt(sid, _text("/slow"))
        await wait_for(lambda: state.running and len(state.entries) > 1)

        # Steer: inserted into the running turn, which goes on
        steer, _ = state.add_pending_user_message(_text("use the retry helper"), "steer")
        response = await connection.prompt(sid, steer.blocks, "steer")
        state.acknowledge_user_message(steer, response.message_id)
        assert state.running
        await wait_for(
            lambda: any("(steered: use the retry helper)" in e.text for e in _agent(state))
        )

        # Queue two, withdraw the first ($/cancel_request): never inserted
        withdrawn = asyncio.create_task(connection.prompt(sid, _text("/echo never"), "queue"))
        queued = asyncio.create_task(connection.prompt(sid, _text("/echo later"), "queue"))
        await asyncio.sleep(0.2)
        assert not queued.done()
        withdrawn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await withdrawn

        # Cancelling the turn keeps the queued message: it starts the next turn
        await connection.cancel(sid)
        later = await asyncio.wait_for(queued, 20)
        await wait_for(lambda: state.stop_reason == "end_turn")

    assert later.message_id.startswith("user-")
    assert _user_texts(state) == ["/slow", "use the retry helper", "/echo later"]
    assert _agent(state)[-1].text == "later"


def _agent(state: SessionState) -> list[MessageEntry]:
    return [e for e in state.entries if isinstance(e, MessageEntry) and e.role == "agent"]


# --- UI ------------------------------------------------------------------------------


async def test_rejected_prompt_is_not_adopted_by_the_next_echo(
    demo_spec: AgentSpec, workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        state = screen.state
        assert state is not None
        assert screen.connection is not None

        async def overloaded(*args: object, **kwargs: object) -> None:
            raise RequestError(OVERLOADED, "Overloaded")

        with monkeypatch.context() as patch:
            patch.setattr(screen.connection, "prompt", overloaded)
            await send(pilot, "/echo hello again")
            await until(pilot, lambda: any(screen.query(NoticeView)))

        # The demo agent echoes the prompt before returning its ID. Both texts match.
        await send(pilot, "/echo hello")
        await until(pilot, lambda: state.stop_reason == "end_turn")
        assert _user_texts(state) == ["/echo hello again", "/echo hello"]


async def test_enter_steers_tab_queues_alt_z_withdraws(demo_spec: AgentSpec, workdir: Path) -> None:
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        state = screen.state
        assert state is not None
        await send(pilot, "/slow")
        await until(pilot, lambda: state.running)
        await until(pilot, lambda: "enter: steer, tab: queue" in str(screen.prompt.placeholder))

        await send(pilot, "look at retry.rs")  # enter: steer
        await until(pilot, lambda: "look at retry.rs" in _user_texts(state))
        assert not state.pending

        prompt = screen.prompt
        prompt.load_text("/echo queued")
        prompt.move_cursor(prompt.document.end)
        await pilot.press("tab")
        await until(pilot, lambda: len(state.pending) == 1)
        assert state.pending[0].delivery == "queue"
        pending = screen.query_one("#pending-prompts")
        assert pending.has_class("-pending")
        assert "queued for the next turn: /echo queued" in str(pending.render())
        assert prompt.text == ""

        await pilot.press("alt+z")  # withdraw: the text comes back
        await until(pilot, lambda: not state.pending)
        assert prompt.text == "/echo queued"
        assert not pending.has_class("-pending")

        await pilot.press("tab")  # queue it again, then cancel the turn
        await until(pilot, lambda: len(state.pending) == 1)
        await pilot.press("escape")
        await until(pilot, lambda: "/echo queued" in _user_texts(state))
        await until(pilot, lambda: state.stop_reason == "end_turn")
        assert not state.pending
        texts = [view.entry.text for view in screen.query(UserMessageView)]
        assert texts == ["/slow", "look at retry.rs", "/echo queued"]
