"""The quota view (``f4``): every pool and meter of the connection's quota snapshot."""

from datetime import UTC, datetime
from typing import TYPE_CHECKING, ClassVar

from aclientp.exceptions import RequestError
from aclientp.schema.v2.base import is_set
from textual import work
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.content import Content
from textual.screen import ModalScreen
from textual.style import Style
from textual.widgets import Static

from acptui.protocol.connection import AgentError
from acptui.protocol.quota import (
    format_reset,
    meter_level,
    meter_name,
    meter_values,
    pool_name,
    pool_state,
    pool_url,
    window_label,
)
from acptui.ui.screens.dialogs import DIALOG_CSS
from acptui.ui.widgets.status import QUOTA_STYLES


if TYPE_CHECKING:
    from aclientp.schema.v2 import QuotaMeter
    from textual.app import ComposeResult

    from acptui.protocol.connection import AgentConnection
    from acptui.protocol.quota import QuotaState


BAR_WIDTH = 20
POOL_STYLES = {
    "available": "$text-success",
    "exhausted": "$text-error",
    "unavailable": "$text-muted",
}


def _bar(meter: QuotaMeter) -> Content:
    percent = meter.used_percent if is_set(meter.used_percent) else None
    if percent is None:
        return Content(" " * (BAR_WIDTH + 1))
    filled = round(min(max(percent, 0.0), 100.0) / 100 * BAR_WIDTH)
    style = QUOTA_STYLES.get(meter_level(meter), "") or "$text-success"
    return Content.assemble(("█" * filled, style), ("░" * (BAR_WIDTH - filled), "$text-muted"), " ")


def quota_content(state: QuotaState, now: datetime | None = None) -> Content:
    """The snapshot as text: pools in the agent's order, two lines per meter.

    A pool's usage page (``url``, web links only) is a line of its own that opens the
    page when clicked: see :func:`usage_pages`.
    """
    if state.received_at is None:
        return Content("No quota data yet.")
    if not state.pools:
        return Content("The agent has no quota data for this account.")
    now = now or datetime.now(UTC).astimezone()
    lines: list[Content] = []
    links: list[str] = []
    for pool in state.pools:
        header: list[tuple[str, str] | str] = [(pool_name(pool), "bold")]
        if (pstate := pool_state(pool)) is not None:
            header += ["  ", (pstate, POOL_STYLES[pstate])]
        lines.append(Content.assemble(*header))
        if is_set(pool.description) and pool.description:
            lines.append(Content.assemble("  ", (pool.description, "$text-muted")))
        if url := pool_url(pool):
            # A click runs QuotaScreen.action_open_usage_page with the pool's position.
            click = Style.from_meta({"@click": f"screen.open_usage_page({len(links)})"})
            links.append(url)
            lines.append(Content.assemble("  ", (url, Style(underline=True) + click)))
        if not pool.meters:
            lines.append(Content.assemble("  ", ("no meters", "$text-muted")))
        for meter in pool.meters:
            name = meter_name(meter)
            if is_set(meter.window) and meter.window:
                name += f" ({window_label(meter.window)})"
            level = meter_level(meter)
            first: list[Content | tuple[str, str] | str] = ["  ", _bar(meter), (name, "bold")]
            if level in {"warning", "exceeded"}:
                first += ["  ", (level or "", QUOTA_STYLES[level])]
            lines.append(Content.assemble(*first))
            details = [meter_values(meter)]
            if is_set(meter.resets_at) and meter.resets_at:
                details.append(format_reset(meter.resets_at, now))
            if detail := " · ".join(d for d in details if d):
                lines.append(Content.assemble("  ", " " * (BAR_WIDTH + 1), (detail, "$text-muted")))
        lines.append(Content(""))
    return Content("\n").join(lines[:-1])


def usage_pages(state: QuotaState) -> list[str]:
    """The usage pages of the snapshot's pools, in the order :func:`quota_content` links them."""
    return [url for pool in state.pools if (url := pool_url(pool))]


class QuotaScreen(ModalScreen[None]):
    """The agent's quota pools and meters; follows ``quota/status_update`` while open."""

    DEFAULT_CSS = "QuotaScreen {" + DIALOG_CSS + "#quota { height: auto; max-height: 65vh; } }"
    BINDINGS: ClassVar = [
        Binding("escape", "close", "Close"),
        Binding("r", "refresh_quota", "Refresh"),
        Binding("o", "open_usage_page", "Usage page"),
    ]

    def __init__(self, connection: AgentConnection) -> None:
        super().__init__()
        self.connection = connection

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static("Quota", id="dialog-title")
            with VerticalScroll(id="quota"):
                yield Static(id="quota-body")
            yield Static(id="dialog-hint")

    def on_mount(self) -> None:
        self.show_quota()
        self.set_interval(1, self.show_quota)  # new snapshots and the reset countdowns

    def show_quota(self) -> None:
        """Render the current snapshot."""
        state = self.connection.quota
        self.query_one("#quota-body", Static).update(quota_content(state))
        received = (
            f"received {state.received_at.astimezone():%H:%M:%S} · "
            if state.received_at is not None
            else ""
        )
        page = "o: usage page · " if usage_pages(state) else ""
        self.query_one("#dialog-hint", Static).update(f"{received}r: refresh · {page}escape: close")

    @work(exclusive=True)
    async def action_refresh_quota(self) -> None:
        """Ask the agent for a fresh snapshot (``quota/status``)."""
        try:
            await self.connection.refresh_quota()
        except (RequestError, ConnectionError, AgentError) as exc:
            self.notify(f"The agent cannot report quota: {exc}", severity="warning")
        self.show_quota()

    def action_open_usage_page(self, index: int = 0) -> None:
        """Open a pool's usage page in the browser (``o``: the first one; or a click on it).

        The link is the agent's: it opens only on this user action, and only web links
        are offered (see :func:`acptui.protocol.quota.pool_url`).
        """
        pages = usage_pages(self.connection.quota)
        if 0 <= index < len(pages):
            self.app.open_url(pages[index])
            self.notify(pages[index], title="Opening link", markup=False)

    def action_close(self) -> None:
        """Close."""
        self.dismiss(None)
