"""Scripted in-memory T3 backend for ``t3tui --demo`` and automated UI tests."""

import asyncio
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import uuid4

from pyt3client.models import (
    ApprovalOption,
    DomainEvent,
    LatestVisibleMessageSummary,
    PendingRuntimeRequestSummary,
    ProjectShell,
    Run,
    ShellSnapshot,
    ShellSnapshotData,
    ShellSynchronized,
    ShellThreadUpdated,
    ThreadEvent,
    ThreadShell,
    ThreadSnapshot,
    ThreadSynchronized,
    TurnItem,
)


if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Mapping

    from pydantic import JsonValue
    from pyt3client.models import ApprovalDecision, ShellStreamItem, ThreadStreamItem
    from pyt3client.tools import ModelSelection


def _iso_now() -> str:
    return datetime.now(UTC).isoformat()


class DemoT3Backend:
    """In-memory T3 backend that streams realistic events, approvals, and replies."""

    def __init__(self, *, stream_delay: float = 0.08) -> None:
        self._delay = stream_delay
        self._seq = 100
        self._shell_queues: list[asyncio.Queue[ShellStreamItem]] = []
        self._thread_queues: dict[str, list[asyncio.Queue[ThreadStreamItem]]] = {}
        self._active_tasks: dict[str, asyncio.Task[None]] = {}

        self._projects: dict[str, ProjectShell] = {
            "proj-acptui": ProjectShell(
                id="proj-acptui",
                title="acptui",
                workspaceRoot="/home/dev/oss/acptui",
                defaultModelSelection={
                    "instanceId": "claude-main",
                    "model": "claude-sonnet-4-5",
                },
            ),
            "proj-pyt3": ProjectShell(
                id="proj-pyt3",
                title="pyt3client",
                workspaceRoot="/home/dev/oss/pyt3client",
                defaultModelSelection={
                    "instanceId": "codex-main",
                    "model": "gpt-5.3-codex",
                },
            ),
        }

        self._threads: dict[str, ThreadShell] = {
            "thr-approval": ThreadShell(
                id="thr-approval",
                projectId="proj-acptui",
                title="Clean up stale build artifacts",
                status="waiting",
                branch="feat/t3-tui",
                modelSelection={"instanceId": "claude-main", "model": "claude-sonnet-4-5"},
                pendingRuntimeRequest=PendingRuntimeRequestSummary(
                    requestId="req-clean-1",
                    kind="command",
                    prompt="rm -rf dist/ .cache/old-build",
                ),
                latestVisibleMessage=LatestVisibleMessageSummary(
                    text="Waiting for approval: rm -rf dist/ .cache/old-build",
                    role="assistant",
                ),
                updatedAt="2026-11-24T05:30:00Z",
            ),
            "thr-streaming": ThreadShell(
                id="thr-streaming",
                projectId="proj-pyt3",
                title="Add subscribeShell native stream",
                status="completed",
                branch="main",
                pinnedAt="2026-11-24T05:00:00Z",
                modelSelection={"instanceId": "codex-main", "model": "gpt-5.3-codex"},
                latestVisibleMessage=LatestVisibleMessageSummary(
                    text="Added `subscribe_shell()` and 210 tests pass.",
                    role="assistant",
                ),
                updatedAt="2026-11-24T05:25:00Z",
            ),
            "thr-review": ThreadShell(
                id="thr-review",
                projectId="proj-acptui",
                title="Investigate slow Markdown rendering",
                status="idle",
                branch="perf/markdown",
                modelSelection={"instanceId": "claude-main", "model": "claude-opus-4-5"},
                latestVisibleMessage=LatestVisibleMessageSummary(
                    text="StreamingMarkdown.sync() batches updates cleanly.",
                    role="assistant",
                ),
                updatedAt="2026-11-24T04:50:00Z",
            ),
        }

        self._items: dict[str, list[TurnItem]] = {
            "thr-approval": [
                TurnItem(
                    id="item-a1",
                    threadId="thr-approval",
                    type="user_message",
                    status="completed",
                    text="Remove the stale build directories so `uv build` starts fresh.",
                ),
                TurnItem(
                    id="item-a2",
                    threadId="thr-approval",
                    type="reasoning",
                    status="completed",
                    text="Checking `dist/` and `.cache/old-build` before running `rm -rf`.",
                ),
                TurnItem(
                    id="item-a3",
                    threadId="thr-approval",
                    type="approval_request",
                    status="waiting",
                    requestId="req-clean-1",
                    requestKind="command",
                    title="Run shell command",
                    prompt="rm -rf dist/ .cache/old-build",
                    reason="Deletes two build directories inside the workspace.",
                    options=[
                        ApprovalOption(decision="accept", label="Allow once"),
                        ApprovalOption(decision="acceptForSession", label="Allow for session"),
                        ApprovalOption(decision="decline", label="Decline"),
                    ],
                ),
            ],
            "thr-streaming": [
                TurnItem(
                    id="item-s1",
                    threadId="thr-streaming",
                    type="user_message",
                    status="completed",
                    text="Add `subscribe_shell()` and command helpers to `pyt3client`.",
                ),
                TurnItem(
                    id="item-s2",
                    threadId="thr-streaming",
                    type="command_execution",
                    status="completed",
                    title="uv run pytest -q",
                    text="210 passed, 6 skipped in 0.74s",
                ),
                TurnItem(
                    id="item-s3",
                    threadId="thr-streaming",
                    type="assistant_message",
                    status="completed",
                    streaming=False,
                    text=(
                        "Done! Added `subscribe_shell()`, `send_message()`, `stop_thread()`, "
                        "`visit_thread()`, and `create_thread()` to `T3NativeClient`.\n\n"
                        "- **Tests:** 210 passed\n"
                        "- **Typecheck:** `ty check` clean"
                    ),
                ),
            ],
            "thr-review": [
                TurnItem(
                    id="item-r1",
                    threadId="thr-review",
                    type="user_message",
                    status="completed",
                    text="Why did streaming Markdown lag on large diffs?",
                ),
                TurnItem(
                    id="item-r2",
                    threadId="thr-review",
                    type="assistant_message",
                    status="completed",
                    streaming=False,
                    text=(
                        "Appending tiny chunks forced a re-parse per token. Syncing to the "
                        "latest full text (`StreamingMarkdown.sync()`) keeps frame times low."
                    ),
                ),
            ],
        }
        self._runs: dict[str, list[Run]] = {tid: [] for tid in self._threads}

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _emit_shell(self, item: ShellStreamItem) -> None:
        for queue in list(self._shell_queues):
            queue.put_nowait(item)

    def _emit_thread(self, thread_id: str, item: ThreadStreamItem) -> None:
        for queue in list(self._thread_queues.get(thread_id, [])):
            queue.put_nowait(item)

    def _upsert_item(self, thread_id: str, item: TurnItem) -> int:
        items = self._items.setdefault(thread_id, [])
        for idx, existing in enumerate(items):
            if existing["id"] == item["id"]:
                items[idx] = item
                break
        else:
            items.append(item)
        seq = self._next_seq()
        self._emit_thread(
            thread_id,
            ThreadEvent(
                kind="event",
                sequence=seq,
                event=DomainEvent(
                    type="turn-item.updated",
                    threadId=thread_id,
                    payload=dict(item),
                ),
            ),
        )
        return seq

    def _update_thread_shell(self, thread: ThreadShell) -> int:
        self._threads[thread["id"]] = thread
        seq = self._next_seq()
        self._emit_shell(
            ShellThreadUpdated(
                kind="thread.updated",
                sequence=seq,
                location="active",
                thread=thread,
            )
        )
        return seq

    async def subscribe_shell(
        self, *, after_sequence: int | None = None
    ) -> AsyncIterator[ShellStreamItem]:
        """Yield initial snapshot, synchronized marker, then live thread updates."""
        _ = after_sequence
        queue: asyncio.Queue[ShellStreamItem] = asyncio.Queue()
        self._shell_queues.append(queue)
        try:
            yield ShellSnapshot(
                kind="snapshot",
                snapshot=ShellSnapshotData(
                    schemaVersion=2,
                    snapshotSequence=self._seq,
                    projects=list(self._projects.values()),
                    threads=list(self._threads.values()),
                    archivedThreads=[],
                ),
            )
            yield ShellSynchronized(kind="synchronized")
            while True:
                yield await queue.get()
        finally:
            if queue in self._shell_queues:
                self._shell_queues.remove(queue)

    async def subscribe_thread(
        self, thread_id: str, *, after_sequence: int | None = None
    ) -> AsyncIterator[ThreadStreamItem]:
        """Yield thread snapshot, synchronized marker, then live thread events."""
        _ = after_sequence
        queue: asyncio.Queue[ThreadStreamItem] = asyncio.Queue()
        self._thread_queues.setdefault(thread_id, []).append(queue)
        try:
            items = list(self._items.get(thread_id, []))
            runs = list(self._runs.get(thread_id, []))
            yield ThreadSnapshot(
                kind="snapshot",
                snapshotSequence=self._seq,
                projection={"turnItems": items, "runs": runs},
            )
            yield ThreadSynchronized(kind="synchronized")
            while True:
                yield await queue.get()
        finally:
            queues = self._thread_queues.get(thread_id, [])
            if queue in queues:
                queues.remove(queue)

    async def send_message(
        self,
        thread_id: str,
        text: str,
        *,
        model_selection: ModelSelection | None = None,
    ) -> int:
        """Record the user message and stream a simulated assistant reply."""
        _ = model_selection
        seq = self._upsert_item(
            thread_id,
            TurnItem(
                id=f"item-u-{uuid4().hex[:8]}",
                threadId=thread_id,
                type="user_message",
                status="completed",
                text=text,
            ),
        )
        task = asyncio.create_task(self._simulate_reply(thread_id, text))
        self._active_tasks[thread_id] = task
        return seq

    async def _simulate_reply(self, thread_id: str, prompt: str) -> None:
        thread = self._threads.get(thread_id)
        if thread is None:
            return
        run_id = f"run-{uuid4().hex[:8]}"
        self._update_run(thread_id, Run(id=run_id, threadId=thread_id, status="running"))
        self._update_thread_shell({
            **thread,
            "status": "running",
            "activeRunId": run_id,
            "updatedAt": _iso_now(),
        })

        reply_id = f"item-m-{uuid4().hex[:8]}"
        chunks = [
            "Got it! ",
            f"Looking at **{prompt.strip()[:60]}**.\n\n",
            "- Checked workspace state\n",
            "- Everything looks good on `t3tui`.",
        ]
        acc = ""
        try:
            for chunk in chunks:
                if self._delay > 0:
                    await asyncio.sleep(self._delay)
                acc += chunk
                self._upsert_item(
                    thread_id,
                    TurnItem(
                        id=reply_id,
                        threadId=thread_id,
                        runId=run_id,
                        type="assistant_message",
                        status="running",
                        streaming=True,
                        text=acc,
                    ),
                )
            self._upsert_item(
                thread_id,
                TurnItem(
                    id=reply_id,
                    threadId=thread_id,
                    runId=run_id,
                    type="assistant_message",
                    status="completed",
                    streaming=False,
                    text=acc,
                ),
            )
            self._update_run(thread_id, Run(id=run_id, threadId=thread_id, status="completed"))
            latest = self._threads[thread_id]
            self._update_thread_shell({
                **latest,
                "status": "completed",
                "activeRunId": None,
                "latestVisibleMessage": LatestVisibleMessageSummary(
                    text=acc.splitlines()[0], role="assistant"
                ),
                "updatedAt": _iso_now(),
            })
        except asyncio.CancelledError:
            self._update_run(thread_id, Run(id=run_id, threadId=thread_id, status="interrupted"))
            latest = self._threads[thread_id]
            self._update_thread_shell({
                **latest,
                "status": "interrupted",
                "activeRunId": None,
                "updatedAt": _iso_now(),
            })
            raise

    def _update_run(self, thread_id: str, run: Run) -> None:
        runs = self._runs.setdefault(thread_id, [])
        for idx, existing in enumerate(runs):
            if existing["id"] == run["id"]:
                runs[idx] = run
                break
        else:
            runs.append(run)
        self._emit_thread(
            thread_id,
            ThreadEvent(
                kind="event",
                sequence=self._next_seq(),
                event=DomainEvent(
                    type="run.updated",
                    threadId=thread_id,
                    runId=run["id"],
                    payload=dict(run),
                ),
            ),
        )

    async def stop_thread(self, thread_id: str) -> int:
        """Cancel the simulated reply if one is running."""
        task = self._active_tasks.pop(thread_id, None)
        if task is not None and not task.done():
            task.cancel()
        return self._next_seq()

    async def visit_thread(self, thread_id: str) -> int:
        """Record a visit timestamp."""
        thread = self._threads.get(thread_id)
        if thread is not None:
            self._threads[thread_id] = {**thread, "lastVisitedAt": _iso_now()}
        return self._next_seq()

    async def respond_to_request(
        self,
        thread_id: str,
        request_id: str,
        *,
        decision: ApprovalDecision | None = None,
        answers: Mapping[str, JsonValue] | None = None,
    ) -> int:
        """Resolve a pending approval request and emit a follow-up assistant note."""
        _ = answers
        for item in self._items.get(thread_id, []):
            if item.get("requestId") == request_id:
                self._upsert_item(thread_id, {**item, "status": "completed"})
                break
        verb = (
            "Approved" if decision in {"accept", "acceptForSession", "acceptAlways"} else "Declined"
        )
        reply = f"{verb} (`{decision}`). Cleanup finished."
        seq = self._upsert_item(
            thread_id,
            TurnItem(
                id=f"item-res-{uuid4().hex[:8]}",
                threadId=thread_id,
                type="assistant_message",
                status="completed",
                streaming=False,
                text=reply,
            ),
        )
        thread = self._threads.get(thread_id)
        if thread is not None:
            self._update_thread_shell({
                **thread,
                "status": "completed",
                "pendingRuntimeRequest": None,
                "latestVisibleMessage": LatestVisibleMessageSummary(text=reply, role="assistant"),
                "updatedAt": _iso_now(),
            })
        return seq

    async def create_thread(
        self,
        project_id: str,
        title: str,
        *,
        model_selection: ModelSelection,
    ) -> tuple[str, int]:
        """Create a new thread in `project_id`."""
        tid = f"thr-{uuid4().hex[:8]}"
        thread = ThreadShell(
            id=tid,
            projectId=project_id,
            title=title,
            status="idle",
            modelSelection={**model_selection},
            createdAt=_iso_now(),
            updatedAt=_iso_now(),
        )
        self._items[tid] = []
        self._runs[tid] = []
        seq = self._update_thread_shell(thread)
        return tid, seq
