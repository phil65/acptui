"""The status line: agent, session, activity, quota, mode / model and context usage."""

from typing import TYPE_CHECKING

from aclientp.schema.v2.base import is_set
from textual.containers import Horizontal
from textual.content import Content
from textual.widgets import Static

from acptui.protocol.quota import indicator
from acptui.ui.render import human_tokens


if TYPE_CHECKING:
    from aclientp.schema.v2 import Usage as TokenCounts
    from textual.app import ComposeResult

    from acptui.protocol.quota import MeterLevel, QuotaState
    from acptui.protocol.state import SessionState


CONTEXT_WARNING = 0.7
CONTEXT_CRITICAL = 0.9
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
QUOTA_STYLES: dict[MeterLevel | None, str] = {
    "warning": "$text-warning",
    "exceeded": "$text-error",
    "unknown": "$text-muted",
}
"""Styles of the quota indicator by meter level (``ok``: plain)."""


def _tokens(usage: TokenCounts) -> str:
    """``1.5k tokens (1.2k in, 300 out, 800 cached)``: the counts the agent reported."""
    parts = [
        f"{human_tokens(count)} {label}"
        for label, count in (
            ("in", usage.input_tokens),
            ("out", usage.output_tokens),
            ("thinking", usage.thought_tokens),
            ("cached", usage.cached_read_tokens),
        )
        if isinstance(count, int)
    ]
    text = f"{human_tokens(usage.total_tokens)} tokens"
    return f"{text} ({', '.join(parts)})" if parts else text


def token_details(state: SessionState) -> str | None:
    """The token counts behind the status line, for its tooltip (``None``: none reported).

    The last turn's tokens, and the session's total with its models when the agent
    reports one (``cumulativeUsage``).
    """
    lines: list[str] = []
    if (turn := state.last_turn_usage) is not None:
        lines.append(f"Last turn: {_tokens(turn)}")
    if state.usage is not None and (total := state.usage.total) is not None:
        lines.append(f"Session: {_tokens(total)}")
        if is_set(total.models):
            lines += [f"  {entry.model}: {_tokens(entry.usage)}" for entry in total.models or ()]
    return "\n".join(lines) or None


MIN_LEFT_WIDTH = 22
"""Columns reserved for activity and agent name on narrow terminals (if they need them)."""


class StatusBar(Horizontal):
    """One line above the footer."""

    DEFAULT_CSS = """
    StatusBar {
        height: 1;
        background: $panel;
        padding: 0 1;
        #status-left { width: 1fr; text-wrap: nowrap; text-overflow: ellipsis; }
        #status-right {
            width: auto; text-wrap: nowrap; text-overflow: ellipsis; padding-left: 2;
        }
    }
    """

    def __init__(self) -> None:
        super().__init__()
        self.agent = ""
        self.connection_state = "starting"
        self.state: SessionState | None = None
        self.account = ""
        """The agent's active account (from ``auth/status``), if known."""
        self.quota: QuotaState | None = None
        """The connection's quota snapshot (see :func:`~acptui.protocol.quota.indicator`)."""
        self._frame = 0
        self._left_width = 0
        """Columns the left side needs."""

    def compose(self) -> ComposeResult:
        yield Static(id="status-left")
        yield Static(id="status-right")

    def on_mount(self) -> None:
        self.set_interval(0.1, self._tick)
        self.refresh_status()

    def on_resize(self) -> None:
        self._update_widths()

    def _update_widths(self) -> None:
        reserved = min(MIN_LEFT_WIDTH, self._left_width)
        right = self.query_one("#status-right", Static)
        right.styles.max_width = max(0, self.size.width - reserved)

    def _tick(self) -> None:
        if self.state is not None and self.state.running:
            self._frame = (self._frame + 1) % len(SPINNER)
            self.refresh_status()

    def refresh_status(self) -> None:
        """Redraw from the current state."""
        left: list[Content | tuple[str, str] | str] = []
        state = self.state
        match self.connection_state:
            case "connected" if state is not None and state.running:
                label = "waiting for you" if state.activity == "requires_action" else "working"
                left.append((f"{SPINNER[self._frame]} {label}  ", "$text-accent"))
            case "connected":
                left.append(("● ", "$text-success"))
            case "starting":
                left.append(("◌ starting  ", "$text-warning"))
            case _:
                left.append(("✘ disconnected  ", "$text-error"))
        left.append((self.agent, "bold"))
        if state is not None and state.title:
            left.append(("  " + state.title, "$text-muted"))
        text = Content.assemble(*left)
        self._left_width = text.cell_length
        self.query_one("#status-left", Static).update(text)
        self._update_widths()
        right = self.query_one("#status-right", Static)
        right.update(self._right())
        details = token_details(state) if state is not None else None
        if right.tooltip != details:
            right.tooltip = details

    def _right(self) -> Content:
        state = self.state
        if state is None:
            return Content("")
        from acptui.ui.screens.dialogs import faster_label, option_value_label, speed_option

        parts: list[Content] = []
        if self.account:
            parts.append(Content(self.account).stylize("$text-muted"))
        if self.quota is not None and (quota := indicator(self.quota)) is not None:
            style = QUOTA_STYLES.get(quota.level, "")
            parts.append(Content.assemble(("quota ", "$text-muted"), (quota.text, style)))
        if state.background:
            parts.append(Content(f"⚙ {len(state.background)} bg").stylize("$text-accent"))
        for option in state.config_options:
            category = option.category if is_set(option.category) else None
            if category in {"mode", "model"}:
                parts.append(
                    Content.assemble(
                        (f"{option.name}: ", "$text-muted"), option_value_label(option)
                    )
                )
        if (speed := speed_option(state.config_options)) and (label := faster_label(speed)):
            parts.append(Content(f"⚡ {label}").stylize("$text-accent"))
        if (usage := state.usage) is not None and usage.used is not None and usage.size:
            used = f"{human_tokens(usage.used)}/{human_tokens(usage.size)}"
            style = (
                "$text-error"
                if usage.fraction > CONTEXT_CRITICAL
                else "$text-warning"
                if usage.fraction > CONTEXT_WARNING
                else ""
            )
            parts.append(Content.assemble(("ctx ", "$text-muted"), (used, style)))
        if (usage := state.usage) is not None and usage.cost is not None:
            parts.append(Content(f"{usage.cost.amount:.2f} {usage.cost.currency}"))
        if (turn := state.last_turn_usage) is not None:
            parts.append(
                Content(f"turn {human_tokens(turn.total_tokens)} tok").stylize("$text-muted")
            )
        return Content("  ").join(parts)
