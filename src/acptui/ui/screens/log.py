"""The agent log: stderr of the agent process and (optionally) the JSON-RPC traffic."""

from typing import TYPE_CHECKING, ClassVar

from rich.text import Text
from textual.binding import Binding
from textual.screen import Screen
from textual.widgets import Footer, RichLog, Static


if TYPE_CHECKING:
    from textual.app import ComposeResult

    from acptui.ui.agent_log import AgentLog, LogLine


STYLES = {
    "stderr": "yellow",
    "incoming": "cyan",
    "outgoing": "green",
    "info": "dim",
    "error": "bold red",
}
PREFIX = {"stderr": "err", "incoming": "<--", "outgoing": "-->", "info": "   ", "error": "!!!"}
MAX_SHOWN = 5000
"""Lines the log view keeps."""


def _line_text(line: LogLine) -> Text:
    return Text.assemble(
        (line.time.strftime("%H:%M:%S "), "dim"),
        (PREFIX[line.kind] + " ", STYLES[line.kind]),
        (line.text, STYLES[line.kind] if line.kind != "stderr" else ""),
    )


class LogScreen(Screen[None]):
    """Live view of the :class:`AgentLog`."""

    DEFAULT_CSS = """
    LogScreen {
        #log-title { height: 1; background: $panel; padding: 0 1; }
        RichLog { height: 1fr; }
    }
    """

    BINDINGS: ClassVar = [
        Binding("escape,ctrl+l", "close", "Back"),
        Binding("t", "toggle_traffic", "Protocol traffic"),
    ]

    def __init__(self, log: AgentLog) -> None:
        super().__init__()
        self.agent_log = log
        self.show_traffic = False
        self._unwritten: list[LogLine] = []
        """Lines not shown yet: written together (one write per line froze a busy agent's log)."""

    def compose(self) -> ComposeResult:
        yield Static("", id="log-title")
        yield RichLog(wrap=True, highlight=False, markup=False, max_lines=MAX_SHOWN)
        yield Footer()

    def on_mount(self) -> None:
        self._reload()
        self.agent_log.subscribe(self._append)

    def on_unmount(self) -> None:
        self.agent_log.unsubscribe(self._append)

    def _reload(self) -> None:
        traffic = "shown" if self.show_traffic else "hidden (t)"
        self.query_one("#log-title", Static).update(
            f"Agent log · stderr · protocol traffic {traffic}"
        )
        self.query_one(RichLog).clear()
        self._unwritten = [line for line in self.agent_log.lines if self._shows(line)]
        self._write()

    def _shows(self, line: LogLine) -> bool:
        return self.show_traffic or line.kind not in {"incoming", "outgoing"}

    def _append(self, line: LogLine) -> None:
        if not self._shows(line):
            return
        self._unwritten.append(line)
        if len(self._unwritten) == 1:  # lines that come in meanwhile join this write
            self.call_later(self._write)

    def _write(self) -> None:
        """Write the lines that came in since the last write (the newest ones only)."""
        lines, self._unwritten = self._unwritten[-MAX_SHOWN:], []
        if lines:
            self.query_one(RichLog).write(Text("\n").join(_line_text(line) for line in lines))

    def action_toggle_traffic(self) -> None:
        """Show or hide the JSON-RPC messages."""
        self.show_traffic = not self.show_traffic
        self._reload()

    def action_close(self) -> None:
        """Back to the session."""
        self.dismiss(None)
