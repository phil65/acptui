"""Tests for the T3 Code Telegram-like TUI (`acptui.t3`)."""

import asyncio
from typing import TYPE_CHECKING

from pyt3client.models import (
    DomainEvent,
    PendingRuntimeRequestSummary,
    ProjectShell,
    ShellSnapshot,
    ShellSnapshotData,
    ShellThreadUpdated,
    ThreadEvent,
    ThreadShell,
    ThreadSnapshot,
    TurnItem,
)
import pytest
from textual.widgets import Button, Input, OptionList

from acptui.t3.app import T3Tui
from acptui.t3.chat import ComposerTextArea, TurnItemWidget
from acptui.t3.demo import DemoT3Backend
from acptui.t3.sidebar import ThreadSidebar
from acptui.t3.state import ThreadTimelineState, WorkspaceState


if TYPE_CHECKING:
    from collections.abc import Callable


async def _until(predicate: Callable[[], bool], *, timeout: float = 3.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            msg = "condition was not met in time"
            raise TimeoutError(msg)
        await asyncio.sleep(0.01)


def test_workspace_state_sorts_waiting_pinned_running_and_detects_attention() -> None:
    ws = WorkspaceState()
    snap = ShellSnapshot(
        kind="snapshot",
        snapshot=ShellSnapshotData(
            schemaVersion=2,
            snapshotSequence=1,
            archivedThreads=[],
            projects=[ProjectShell(id="p1", title="acptui", workspaceRoot="/srv/acptui")],
            threads=[
                ThreadShell(
                    id="t-old",
                    projectId="p1",
                    title="Old",
                    status="idle",
                    updatedAt="2026-01-01T00:00:00Z",
                ),
                ThreadShell(
                    id="t-pin",
                    projectId="p1",
                    title="Pinned",
                    status="idle",
                    pinnedAt="2026-01-02T00:00:00Z",
                    updatedAt="2026-01-02T00:00:00Z",
                ),
                ThreadShell(
                    id="t-run",
                    projectId="p1",
                    title="Running",
                    status="running",
                    updatedAt="2026-01-03T00:00:00Z",
                ),
                ThreadShell(
                    id="t-wait",
                    projectId="p1",
                    title="Waiting",
                    status="waiting",
                    updatedAt="2026-01-01T00:00:00Z",
                ),
            ],
        ),
    )
    ws.apply_shell(snap)
    assert [t["id"] for t in ws.sorted_threads()] == ["t-wait", "t-pin", "t-run", "t-old"]
    assert [t["id"] for t in ws.sorted_threads("pin")] == ["t-pin"]

    ws.select_thread("t-pin")
    change = ws.apply_shell(
        ShellThreadUpdated(
            kind="thread.updated",
            sequence=2,
            location="active",
            thread=ThreadShell(
                id="t-run",
                projectId="p1",
                title="Running",
                status="waiting",
                pendingRuntimeRequest=PendingRuntimeRequestSummary(requestId="r1", kind="command"),
            ),
        )
    )
    assert change.attention_thread_id == "t-run"
    assert change.attention_reason == "waiting"
    assert "t-run" in ws.unread_ids


def test_thread_timeline_state_tracks_streaming_upserts() -> None:
    tl = ThreadTimelineState(thread_id="t1")
    changes = tl.apply(
        ThreadSnapshot(
            kind="snapshot",
            snapshotSequence=5,
            projection={
                "turnItems": [
                    {
                        "id": "i1",
                        "threadId": "t1",
                        "type": "user_message",
                        "status": "completed",
                        "text": "Hi",
                    }
                ],
                "runs": [],
            },
        )
    )
    assert len(changes) == 1
    assert changes[0].kind == "reset"
    assert len(tl.ordered_items) == 1

    ev1 = ThreadEvent(
        kind="event",
        sequence=6,
        event=DomainEvent(
            type="turn-item.updated",
            threadId="t1",
            payload={
                "id": "i2",
                "threadId": "t1",
                "type": "assistant_message",
                "status": "running",
                "streaming": True,
                "text": "Hel",
            },
        ),
    )
    ev2 = ThreadEvent(
        kind="event",
        sequence=7,
        event=DomainEvent(
            type="turn-item.updated",
            threadId="t1",
            payload={
                "id": "i2",
                "threadId": "t1",
                "type": "assistant_message",
                "status": "completed",
                "streaming": False,
                "text": "Hello!",
            },
        ),
    )
    assert tl.apply(ev1)[0].kind == "item_added"
    assert tl.apply(ev2)[0].kind == "item_updated"
    assert [it["id"] for it in tl.ordered_items] == ["i1", "i2"]
    assert tl.items["i2"]["text"] == "Hello!"


@pytest.mark.asyncio
async def test_t3_tui_demo_approval_switch_and_send() -> None:
    backend = DemoT3Backend(stream_delay=0)
    app = T3Tui(backend, env_label="demo")
    async with app.run_test(size=(120, 36)) as pilot:
        await _until(lambda: app.workspace.active_thread_id == "thr-approval")
        await _until(lambda: len(list(app.query(TurnItemWidget))) == 3)
        await _until(lambda: any(b.has_class("approval-btn") for b in app.query(Button)))

        # Inline approval button resolves the waiting request
        await pilot.pause()
        allow_btn = next(
            b for b in app.query(Button) if b.has_class("approval-btn") and b.name == "accept"
        )
        allow_btn.press()
        await _until(lambda: app.workspace.threads["thr-approval"]["status"] == "completed")
        await _until(lambda: len(list(app.query(TurnItemWidget))) == 4)

        # Send a message in the active thread and receive a streamed reply
        composer = app.query_one("#composer", ComposerTextArea)
        composer.focus()
        composer.insert("Run tests please")
        await pilot.press("enter")
        await _until(
            lambda: any(
                "Run tests please" in (w.item.get("text") or "")
                for w in app.query(TurnItemWidget)
                if w.item["type"] == "assistant_message"
            )
        )

        # Filter sidebar
        filt = app.query_one("#thread-filter", Input)
        filt.value = "subscribeShell"
        await pilot.pause()
        opt_list = app.query_one("#thread-list", OptionList)
        assert opt_list.option_count == 1

        # Toggle sidebar with Ctrl+B
        sidebar = app.query_one(ThreadSidebar)
        assert not sidebar.has_class("-hidden")
        await pilot.press("ctrl+b")
        assert sidebar.has_class("-hidden")


def test_threads_of_a_group_are_newest_first() -> None:
    ws = WorkspaceState()
    snap = ShellSnapshot(
        kind="snapshot",
        snapshot=ShellSnapshotData(
            schemaVersion=2,
            snapshotSequence=1,
            archivedThreads=[],
            projects=[ProjectShell(id="p1", title="acptui", workspaceRoot="/srv/acptui")],
            threads=[
                ThreadShell(
                    id="a",
                    projectId="p1",
                    title="Old",
                    status="idle",
                    updatedAt="2026-01-01T00:00:00Z",
                ),
                ThreadShell(
                    id="b",
                    projectId="p1",
                    title="New",
                    status="idle",
                    updatedAt="2026-02-01T00:00:00Z",
                ),
            ],
        ),
    )
    ws.apply_shell(snap)
    assert [t["id"] for t in ws.sorted_threads()] == ["b", "a"]


async def test_agent_text_in_items_is_not_textual_markup() -> None:
    """Tool output and approval reasons with ``[/x]`` show as they are (no MarkupError)."""
    from textual.app import App

    item = TurnItem(
        id="i1",
        threadId="t1",
        type="approval_request",
        status="waiting",
        prompt="Run [/x]?",
        reason="because [/y]",
    )
    tool = TurnItem(id="i2", threadId="t1", type="command", status="completed", title="[/z]")

    class ItemsApp(App[None]):
        def compose(self):
            yield TurnItemWidget(item)
            yield TurnItemWidget(tool)

    app = ItemsApp()
    async with app.run_test() as pilot:
        await pilot.pause()
        texts = " ".join(str(w.render()) for w in app.query("Static"))
        assert "Run [/x]?" in texts
        assert "because [/y]" in texts
        assert app.return_code is None
