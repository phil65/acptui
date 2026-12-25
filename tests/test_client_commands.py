"""acptui's own slash commands and the Markdown export."""

from typing import TYPE_CHECKING

from acptui.config import Settings
from acptui.protocol.export import fence, session_markdown
from acptui.protocol.state import SessionState
from acptui.ui.app import AcpTui
from acptui.ui.screens import session as session_module
from acptui.ui.screens.picker import AgentPicker
from acptui.ui.widgets.blocks import NoticeView, UserMessageView
from acptui.ui.widgets.prompt import CompletionList
from tests.test_app import SIZE, connected, send, stop_reason, until


if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from acptui.config import AgentSpec


def test_fence_outgrows_backticks() -> None:
    assert fence("a ``` b") == "````\na ``` b\n````"


def test_markdown_export_of_a_local_timeline() -> None:
    from aclientp.schema.v2 import TextContent

    state = SessionState("s1", "/work")
    state.title = "Fix_the_bug"
    state.add_local_user_message([TextContent(text="please **fix** it")])
    state.add_notice("warning", "Careful_now", "a *plain* note")
    text = session_markdown(state, "Demo agent")
    assert text.startswith("# Fix\\_the\\_bug\n\n*Demo agent · /work*")
    assert "## You\n\nplease **fix** it" in text
    assert "**Warning:** Careful\\_now\n\n> a \\*plain\\* note" in text


def test_markdown_export_of_a_shell_command_with_backticks() -> None:
    from acptui.protocol.export import entry_markdown
    from acptui.protocol.state import ShellEntry
    from acptui.shell import ShellCommand

    command = ShellCommand("echo `date`", "/work", bytearray(b"today\n"), exit_code=0)
    text = entry_markdown(ShellEntry(command), "/work")
    assert text.startswith("**Shell:** `` $ echo `date` ``\n\n```\ntoday\n```")


def test_export_and_copy_include_terminal_output_and_plain_shell_output() -> None:
    """#40: export and block_text include terminal output and strip ANSI from shell output."""
    import base64

    from aclientp.schema.v2 import (
        Terminal,
        TerminalExitStatus,
        TerminalOutputChunk,
        TerminalUpdate,
        ToolCallSessionUpdate,
    )

    from acptui.protocol.state import SessionState, ShellEntry, ToolCallEntry
    from acptui.shell import ShellCommand
    from acptui.ui.block_actions import block_text
    from acptui.ui.widgets.blocks import ToolCallView
    from acptui.ui.widgets.terminal import ShellView

    state = SessionState("s1", "/work")
    state.apply(
        TerminalUpdate(
            terminal_id="t1",
            command="pytest -q",
            exit_status=TerminalExitStatus(exit_code=0),
        )
    )
    state.apply(
        TerminalOutputChunk(
            terminal_id="t1",
            data=base64.b64encode(b"\x1b[32m3 passed\x1b[0m\n").decode(),
        )
    )
    state.apply(
        ToolCallSessionUpdate(
            tool_call_id="call1",
            title="Run tests",
            kind="execute",
            status="completed",
            content=[Terminal(terminal_id="t1")],
        )
    )
    shell_cmd = ShellCommand(
        "ls --color",
        "/work",
        bytearray(
            b"\x1b[31mred.txt\x1b[0m\r\n" + b"".join(f"line {i}\n".encode() for i in range(60))
        ),
        exit_code=0,
    )
    state.add_shell_command(shell_cmd)

    md = session_markdown(state, "Demo")
    assert "$ pytest -q" in md
    assert "3 passed" in md
    assert "exit 0" in md
    assert "\x1b[" not in md
    assert "red.txt" in md

    tool_entry = next(e for e in state.entries if isinstance(e, ToolCallEntry))
    tool_view = ToolCallView(tool_entry, state, "auto")
    copied_tool = block_text(tool_view)
    assert "Run tests" in copied_tool
    assert "$ pytest -q" in copied_tool
    assert "3 passed" in copied_tool
    assert "exit 0" in copied_tool

    shell_entry = next(e for e in state.entries if isinstance(e, ShellEntry))
    shell_view = ShellView(shell_entry, "/work")
    copied_shell = block_text(shell_view)
    assert "$ ls --color" in copied_shell
    assert "red.txt" in copied_shell
    assert "line 0" in copied_shell
    assert "line 59" in copied_shell
    assert "\x1b[" not in copied_shell
    assert "▌" not in copied_shell


def test_markdown_export_of_every_entry_kind() -> None:
    from aclientp.schema.v2 import (
        AgentThought,
        CompactionSummaryChunk,
        CompactionUpdate,
        Content,
        Diff,
        DiffPatch,
        ModifyDiffChange,
        PlanEntry,
        PlanItems,
        PlanMarkdown,
        PlanRemoved,
        PlanUpdate,
        SessionMessage,
        SubagentUpdate,
        TextContent,
        ToolCallSessionUpdate,
    )

    state = SessionState("s1", "/work")
    updates = [
        AgentThought(message_id="t1", content=[TextContent(text="pondering\nmore")]),
        SessionMessage(message_id="m1", content=[TextContent(text="from the child")]),
        ToolCallSessionUpdate(
            tool_call_id="c1",
            title="Run `ls`",
            status="completed",
            content=[
                Content(content=TextContent(text="a.py\nb.py")),
                Diff(
                    changes=[ModifyDiffChange(path="/work/a.py")],
                    patch=DiffPatch(format="git_patch", text="+new line"),
                ),
            ],
        ),
        PlanUpdate(
            plan=PlanItems(
                plan_id="p1",
                entries=[
                    PlanEntry(content="Think", priority="high", status="completed"),
                    PlanEntry(content="Act", priority="low", status="pending"),
                ],
            )
        ),
        PlanUpdate(plan=PlanMarkdown(plan_id="p2", content="1. Read\n2. Write")),
        PlanUpdate(plan=PlanMarkdown(plan_id="p3", content="gone")),
        PlanRemoved(plan_id="p3"),
        CompactionUpdate(compaction_id="k1", status="completed"),
        CompactionSummaryChunk(compaction_id="k1", content=TextContent(text="we talked")),
        SubagentUpdate(session_id="sub", title="Helper_1", description="Looks *things* up"),
    ]
    for update in updates:
        state.apply(update)
    text = session_markdown(state, "Demo agent")
    assert "**Thinking**\n\n> pondering\n> more" in text
    assert "### Session message\n\n> from the child" in text
    assert "**Tool call:** Run \\`ls\\` (completed)\n\n```\na.py\nb.py\n```" in text
    assert "```diff\n+new line\n```" in text
    assert "**Plan**\n\n- [x] Think\n- [ ] Act" in text
    assert "**Plan**\n\n1. Read\n2. Write" in text
    assert "gone" not in text  # a removed plan is left out
    assert "*Context compaction (completed)*\n\n> we talked" in text
    assert "**Subagent:** Helper\\_1\n\nLooks *things* up" in text


async def test_client_commands(
    demo_spec: AgentSpec, workdir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copied: list[str] = []
    monkeypatch.setattr(session_module.platformdirs, "user_downloads_path", lambda: tmp_path)
    app = AcpTui(Settings(), workdir, demo_spec)
    monkeypatch.setattr(app, "copy_to_clipboard", copied.append)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        completions = screen.query_one(CompletionList)
        await until(pilot, lambda: bool(screen.prompt.commands))
        await pilot.press(*"/acptui:ex")
        await until(pilot, lambda: completions.is_shown)
        assert [c.label for c in completions.completions] == ["/acptui:export"]
        assert "(acptui)" in str(completions.get_option_at_index(0).prompt)
        screen.prompt.load_text("")

        await send(pilot, "/echo hello")
        await until(pilot, lambda: stop_reason(screen) == "end_turn")
        await send(pilot, "/acptui:export")
        [path] = tmp_path.glob("acptui_*.md")
        exported = path.read_text(encoding="utf-8")
        assert "## You\n\n/echo hello" in exported
        assert "## Agent" in exported
        assert copied == [exported]
        assert len(screen.query(UserMessageView)) == 1  # the command was not sent to the agent

        await send(pilot, "/acptui:rename Better title")
        await until(
            pilot, lambda: screen.state is not None and screen.state.title == "Better title"
        )

        await send(pilot, "/acptui:about")
        await until(
            pilot, lambda: any(n.entry.title == "About acptui" for n in screen.query(NoticeView))
        )
        about = next(n for n in screen.query(NoticeView) if n.entry.title == "About acptui")
        assert "aclientp" in (about.entry.description or "")

        await send(pilot, "/acptui:clear")
        await until(pilot, lambda: not screen.query(UserMessageView))
        assert screen.state is not None
        assert screen.state.entries  # the history is kept

        await send(pilot, "/acptui:tab")
        await until(pilot, lambda: isinstance(app.screen, AgentPicker))
        await pilot.press("escape")
        assert app.screen is screen
        await send(pilot, "/acptui:close")
        await until(pilot, lambda: not app.tabs)
