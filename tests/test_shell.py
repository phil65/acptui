import asyncio
import sys
import tempfile
from typing import TYPE_CHECKING

from aclientp.schema.v2 import EmbeddedResource, TextContent, TextResourceContents
import pytest

from acptui.config import Settings
from acptui.protocol.content import describe_block
from acptui.protocol.prompt import PromptOptions, shell_block
from acptui.protocol.state import MessageEntry
from acptui.shell import (
    ProcessShell,
    PtyShell,
    ShellCommand,
    clean_output,
    pick_shell,
    plain_text,
)
from acptui.ui.app import AcpTui
from acptui.ui.widgets.terminal import ShellView
from tests.test_app import SIZE, connected, send, stop_reason, until


if TYPE_CHECKING:
    from pathlib import Path

    from acptui.config import AgentSpec
    from acptui.shell import Shell


POSIX_SHELL = pick_shell()
needs_pty = pytest.mark.skipif(POSIX_SHELL is None, reason="needs bash or zsh (POSIX)")


async def finished(shell: Shell, command: str, timeout: float = 15) -> ShellCommand:
    """Run a command and wait until it is done."""
    entry = await shell.run(command)
    await until_done(shell, entry, timeout)
    return entry


async def until_done(shell: Shell, entry: ShellCommand, timeout: float = 15) -> None:
    try:
        async with asyncio.timeout(timeout):
            while not entry.done:
                await asyncio.sleep(0.02)
    except TimeoutError:
        details = f"{len(shell._unsent)} bytes unsent, " if isinstance(shell, PtyShell) else ""
        details += f"{len(entry.output)} received, the last {bytes(entry.output[-200:])!r}"
        pytest.fail(f"{POSIX_SHELL}: {entry.command[:60]!r} did not finish; {details}")


async def until_output(entry: ShellCommand, expected: bytes) -> None:
    async with asyncio.timeout(15):
        while expected not in entry.output:
            await asyncio.sleep(0.02)


def test_clean_output_keeps_colors_only() -> None:
    raw = b"\x1b]0;title\x07\x1b[?2004h\x1b[31mred\x1b[0m\x1b[K done\r\n"
    assert clean_output(raw) == b"\x1b[31mred\x1b[0m done\r\n"
    assert plain_text(raw) == "red done"


def test_plain_text_resolves_carriage_return_redraws() -> None:
    assert plain_text(b"10%\r50%\r100%\r\nok\r\n") == "100%\nok"


def test_context_text_cuts_long_output() -> None:
    command = ShellCommand("seq 1000", "/tmp", exit_code=0)
    command.append("".join(f"{i}\n" for i in range(1000)).encode())
    text = command.context_text()
    assert text.startswith("$ seq 1000\n(exit code 0, in /tmp)")
    assert "lines omitted" in text
    assert "\n0\n" in text  # the start
    assert text.rstrip().endswith("999")  # the end


def test_shell_block_is_an_embedded_resource() -> None:
    command = ShellCommand("ls -la", "/tmp", exit_code=0)
    command.append(b"a\r\nb\r\n")
    block = shell_block(command, PromptOptions(embedded_context=True))
    assert isinstance(block, EmbeddedResource)
    assert isinstance(block.resource, TextResourceContents)
    assert "a\nb" in block.resource.text
    assert describe_block(block) == "shell: $ ls -la"
    fallback = shell_block(command, PromptOptions())
    assert isinstance(fallback, TextContent)
    assert "ls -la" in fallback.text


@needs_pty
async def test_pty_shell_keeps_state_between_commands(tmp_path: Path) -> None:
    (tmp_path / "sub").mkdir()
    assert POSIX_SHELL is not None
    shell = PtyShell(POSIX_SHELL, tmp_path, None)
    try:
        assert plain_text(bytes((await finished(shell, "echo hello")).output)) == "hello"
        moved = await finished(shell, "cd sub && export ACPTUI_TEST=42")
        assert moved.exit_code == 0
        assert shell.cwd == str(tmp_path / "sub")
        after = await finished(shell, "echo $ACPTUI_TEST # a comment")
        assert plain_text(bytes(after.output)) == "42"
        assert after.cwd == str(tmp_path / "sub")
        assert (await finished(shell, "false")).exit_code == 1
        loop = await finished(shell, "for i in 1 2; do\n  echo $i\ndone")
        assert plain_text(bytes(loop.output)) == "1\n2"
    finally:
        shell.close()


@needs_pty
async def test_pty_shell_input_interrupt_and_exit(tmp_path: Path) -> None:
    assert POSIX_SHELL is not None
    shell = PtyShell(POSIX_SHELL, tmp_path, None)
    try:
        reading = await shell.run("read name; echo hi $name")
        await asyncio.sleep(0.2)
        await shell.send_input("there")
        async with asyncio.timeout(10):
            while not reading.done:
                await asyncio.sleep(0.02)
        assert plain_text(bytes(reading.output)) == "hi there"

        sleeping = await shell.run("sleep 30")
        await asyncio.sleep(0.3)
        await shell.interrupt()
        async with asyncio.timeout(10):
            while not sleeping.done:
                await asyncio.sleep(0.02)
        assert sleeping.exit_code == 130

        assert (await finished(shell, "exit 3")).exit_code == 3
        assert not shell.running
        again = await finished(shell, "echo back")  # a new shell, same directory
        assert plain_text(bytes(again.output)) == "back"
    finally:
        shell.close()


@needs_pty
async def test_second_interrupt_ends_a_shell_that_stopped_reporting(tmp_path: Path) -> None:
    assert POSIX_SHELL is not None
    shell = PtyShell(POSIX_SHELL, tmp_path, None)
    try:
        replaced = await shell.run("exec sh")  # no prompt hook any more: never finishes
        await asyncio.sleep(0.5)
        await shell.interrupt()
        await asyncio.sleep(0.5)
        assert not replaced.done
        await shell.interrupt()
        assert replaced.exit_code == -1
        assert not shell.busy
        fresh = await finished(shell, "pwd")
        assert plain_text(bytes(fresh.output)) == str(tmp_path)
    finally:
        shell.close()


async def test_process_shell_runs_each_command(tmp_path: Path) -> None:
    shell = ProcessShell(tmp_path, None)
    entry = await finished(shell, "echo hello")
    assert entry.exit_code == 0
    assert "hello" in plain_text(bytes(entry.output))
    failing = await finished(shell, "exit 2" if sys.platform != "win32" else "exit /b 2")
    assert failing.exit_code == 2


async def test_shell_mode_sends_output_with_the_next_prompt(
    demo_spec: AgentSpec, workdir: Path
) -> None:
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        prompt = screen.prompt
        await pilot.press("!")
        assert prompt.shell_mode
        assert prompt.text == ""  # the "!" switches mode, it isn't typed
        await send(pilot, "echo from-the-shell")
        await until(pilot, lambda: bool(screen.shell_context))
        assert screen.query(ShellView)
        assert prompt.shell_history == ["echo from-the-shell"]

        await pilot.press("escape")
        assert not prompt.shell_mode
        await send(pilot, "/echo what did it print?")
        await until(pilot, lambda: stop_reason(screen) is not None)
        assert screen.state is not None
        user = [e for e in screen.state.entries if isinstance(e, MessageEntry) and e.role == "user"]
        shells = [b for b in user[-1].blocks if isinstance(b, EmbeddedResource)]
        assert len(shells) == 1
        assert isinstance(shells[0].resource, TextResourceContents)
        assert "from-the-shell" in shells[0].resource.text
        assert not screen.shell_context  # sent once


async def test_shell_output_can_be_dropped(demo_spec: AgentSpec, workdir: Path) -> None:
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        await pilot.press("!")
        await send(pilot, "echo nope")
        await until(pilot, lambda: bool(screen.shell_context))
        await pilot.press("ctrl+g")
        assert not screen.shell_context
        await pilot.press("backspace")  # on an empty prompt: back to the agent
        assert not screen.prompt.shell_mode


@needs_pty
@pytest.mark.parametrize(
    ("command", "output", "exit_code"),
    [
        ("echo one\necho two\nsleep 0.1; echo three; (exit 3)", "one\ntwo\nthree", 3),
        ("# a comment\n\necho after", "after", 0),
        ('cat <<EOF\n\tit\'s \\\\ "x"!\nEOF', '\tit\'s \\ "x"!', 0),
        ("for i in 1 2; do\n  echo $i\ndone", "1\n2", 0),
    ],
)
async def test_input_of_several_lines_is_one_entry(
    command: str, output: str, exit_code: int, tmp_path: Path
) -> None:
    assert POSIX_SHELL is not None
    shell = PtyShell(POSIX_SHELL, tmp_path, None)
    try:
        entry = await finished(shell, command)
        assert plain_text(bytes(entry.output)) == output
        assert entry.exit_code == exit_code
        following = await finished(shell, "echo next")
        assert plain_text(bytes(following.output)) == "next"
        assert following.exit_code == 0
    finally:
        shell.close()


@needs_pty
@pytest.mark.parametrize("first", ["sleep 30", "sh -c 'sleep 30'", "sleep 30 | cat"])
async def test_interrupt_stops_all_lines(first: str, tmp_path: Path) -> None:
    assert POSIX_SHELL is not None
    shell = PtyShell(POSIX_SHELL, tmp_path, None)
    try:
        entry = await shell.run(f"echo ready\n{first}\ntouch pushed")
        await until_output(entry, b"ready")
        await asyncio.sleep(0.3)  # let the program start
        await shell.interrupt()
        await until_done(shell, entry)
        assert entry.exit_code in {130, 1}  # 1: bash 3.2 (macOS)
        assert not (tmp_path / "pushed").exists()
        following = await finished(shell, "echo next")
        assert plain_text(bytes(following.output)) == "next"
    finally:
        shell.close()


@needs_pty
async def test_lines_share_the_state_of_the_shell(tmp_path: Path) -> None:
    (tmp_path / "sub").mkdir()
    assert POSIX_SHELL is not None
    shell = PtyShell(POSIX_SHELL, tmp_path, None)
    try:
        await finished(shell, "ACPTUI_TEST=5\ncd sub")
        assert shell.cwd == str(tmp_path / "sub")
        entry = await finished(shell, "echo $ACPTUI_TEST")
        assert plain_text(bytes(entry.output)) == "5"
    finally:
        shell.close()


@needs_pty
async def test_long_command_is_read_from_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Typed input is safe up to 1024 bytes: beyond that macOS garbles it
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scripts))
    assert POSIX_SHELL is not None
    shell = PtyShell(POSIX_SHELL, tmp_path, None)
    typed: list[bytes] = []
    write = shell._write

    def record(data: str | bytes) -> None:
        typed.append(data.encode() if isinstance(data, str) else data)
        write(data)

    monkeypatch.setattr(shell, "_write", record)
    try:
        names = " ".join(f"build/module_{index:05d}.txt" for index in range(3000))
        entry = await finished(shell, f"printf '%s\\n' {names} | tail -n 1")
        assert plain_text(bytes(entry.output)) == "build/module_02999.txt"

        text = "ä'!\\" * 300  # fewer characters than bytes
        entry = await finished(
            shell, f"cat <<'EOF'\n{text}\nEOF\nACPTUI_TEST=5; cd scripts; (exit 3)"
        )
        assert plain_text(bytes(entry.output)) == text
        assert entry.exit_code == 3
        assert shell.cwd == str(scripts)
        entry = await finished(shell, "echo $? $ACPTUI_TEST")
        assert plain_text(bytes(entry.output)) == "3 5"

        entry = await shell.run(f": {names}; ls -l; read answer; echo $answer")
        await until_output(entry, b"acptui-")
        (script,) = scripts.iterdir()
        assert script.stat().st_mode & 0o777 == 0o600
        shell.close()  # while it runs
        assert not list(scripts.iterdir())
        assert max(len(data) for data in typed) <= 1024
    finally:
        shell.close()


@needs_pty
async def test_shell_stays_if_the_file_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert POSIX_SHELL is not None
    shell = PtyShell(POSIX_SHELL, tmp_path, None)
    try:
        await finished(shell, "ACPTUI_TEST=5")
        with monkeypatch.context() as patch:
            patch.setattr(tempfile, "tempdir", str(tmp_path / "missing"))
            failed = await shell.run("echo one\necho two")
        assert failed.exit_code == -1
        assert "no temporary file" in plain_text(bytes(failed.output))
        entry = await finished(shell, "echo $ACPTUI_TEST")
        assert plain_text(bytes(entry.output)) == "5"
    finally:
        shell.close()


@needs_pty
async def test_long_input_arrives_completely(tmp_path: Path) -> None:
    assert POSIX_SHELL is not None
    shell = PtyShell(POSIX_SHELL, tmp_path, None)
    try:
        entry = await shell.run("echo ready; cat > typed.txt; echo done")
        await until_output(entry, b"ready")
        lines = [f"line {index}" for index in range(5000)]
        await shell.send_input("\n".join(lines))
        await shell.send_input("\x04")  # end of file
        await until_done(shell, entry)
        assert (tmp_path / "typed.txt").read_text(encoding="utf-8").split("\n")[:5000] == lines
    finally:
        shell.close()


@needs_pty
async def test_clicking_interrupt_button_on_shell_view(demo_spec: AgentSpec, workdir: Path) -> None:
    """#25: clicking the interrupt button of a running ShellView does not crash."""
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        await pilot.press("!")
        screen.prompt.insert("echo started && sleep 30")
        await pilot.press("enter")
        await until(pilot, lambda: bool(screen.query(ShellView)))
        shell_view = screen.query_one(ShellView)
        await until(pilot, lambda: b"started" in shell_view.command.output)
        await pilot.click("#terminal-cancel")
        await until(pilot, lambda: shell_view.command.done)
        assert app.return_code is None
        assert shell_view.command.exit_code != 0


@needs_pty
async def test_second_shell_command_while_starting_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#37: a second run() while the shell is still starting must not mix with the first."""
    assert POSIX_SHELL is not None
    shell = PtyShell(POSIX_SHELL, tmp_path, None)
    started_evt = asyncio.Event()
    release_evt = asyncio.Event()
    orig_start = shell.start

    async def slow_start() -> None:
        shell.starting = True
        started_evt.set()
        await release_evt.wait()
        await orig_start()

    monkeypatch.setattr(shell, "start", slow_start)
    try:
        first = asyncio.create_task(shell.run("echo one"))
        await started_evt.wait()
        assert shell.starting
        with pytest.raises(RuntimeError, match="starting"):
            await shell.run("echo two")
        release_evt.set()
        entry = await first
        await until_done(shell, entry)
        assert plain_text(bytes(entry.output)) == "one"
    finally:
        shell.close()


@needs_pty
async def test_running_shell_command_updates_after_fork(
    demo_spec: AgentSpec, workdir: Path
) -> None:
    """#31: a shell command still running across a fork updates and finishes in the fork."""
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        source = screen.state
        assert source is not None
        await screen._run_shell("echo started; sleep 0.5; echo finished")
        await until(pilot, lambda: bool(screen.query(ShellView)))
        await until(pilot, lambda: b"started" in screen.query_one(ShellView).command.output)
        await screen._fork(source, None)
        assert screen.state is not None
        assert screen.state is not source
        await until(pilot, lambda: bool(screen.query(ShellView)))
        shell_view = screen.query_one(ShellView)
        await until(pilot, lambda: shell_view.command.done)
        await until(
            pilot, lambda: "finished" in str(shell_view.query_one("#terminal-text").render())
        )
        assert shell_view.command.exit_code == 0
        await until(
            pilot, lambda: "exit 0" in str(shell_view.query_one(".terminal-header").render())
        )
        assert "running" not in str(shell_view.query_one(".terminal-header").render())
