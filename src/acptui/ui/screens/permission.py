"""The permission dialog: the agent's question, what it wants to do, and its options."""

import re
from typing import TYPE_CHECKING, ClassVar

from aclientp.schema.v2 import (
    CancelledPermissionOutcome,
    CommandPermissionSubject,
    Content as ToolContent,
    Diff,
    EmbeddedResource,
    ImageContent,
    RequestPermissionResponse,
    SelectedPermissionOutcome,
    SessionReference,
    Terminal,
    TextContent,
    TextResourceContents,
    ToolCallPermissionSubject,
    UnknownPermissionSubject,
)
from aclientp.schema.v2.base import is_set
from rich.text import Text
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.widgets import Button, Static

from acptui.protocol.content import content_markdown, describe_block, for_user, relative_display
from acptui.shell import plain_text
from acptui.ui.markdown import AgentMarkdown
from acptui.ui.render import tool_icon
from acptui.ui.screens.request import RequestDialog
from acptui.ui.widgets.blocks import MAX_TEXT_LINES, raw_json
from acptui.ui.widgets.diff import DiffView


if TYPE_CHECKING:
    from aclientp.schema.v2 import (
        ContentBlock,
        PermissionOption,
        RequestPermissionRequest,
        ToolCallContent,
    )
    from textual.app import ComposeResult
    from textual.widget import Widget
    from textual.widgets.button import ButtonVariant

    from acptui.config import DiffViewMode
    from acptui.protocol.state import SessionState, ToolCallEntry


VARIANTS: dict[str, ButtonVariant] = {
    "allow_once": "success",
    "allow_always": "primary",
    "reject_once": "error",
    "reject_always": "error",
}


def cancelled() -> RequestPermissionResponse:
    """The response for a request nobody answered (e.g. the turn was cancelled)."""
    return RequestPermissionResponse(outcome=CancelledPermissionOutcome())


def selected(option_id: str) -> RequestPermissionResponse:
    """The response selecting an option."""
    return RequestPermissionResponse(outcome=SelectedPermissionOutcome(option_id=option_id))


def _detail_text_widget(text: str) -> Widget:
    """Render tool text inside the permission dialog (ANSI, Markdown, or plain)."""
    lines = text.splitlines()
    note = ""
    if len(lines) > MAX_TEXT_LINES:
        note = f"\n… {len(lines) - MAX_TEXT_LINES} more lines"
        text = "\n".join(lines[:MAX_TEXT_LINES])
    if "\x1b[" in text:
        return Static(Text.from_ansi(text + note), classes="detail-text")
    if "```" in text or re.search(r"^#{1,6}\s", text, re.MULTILINE):
        return AgentMarkdown(text + note, classes="detail-markdown")
    return Static(Content(text.rstrip("\n") + note), classes="detail-text")


class OptionButton(Button):
    """A button for one permission option."""

    def __init__(self, label: str | Content, option_id: str, variant: ButtonVariant) -> None:
        super().__init__(label, variant=variant, compact=True)
        self.option_id = option_id


class PermissionScreen(RequestDialog[RequestPermissionResponse]):
    """Asks the user to pick one of the agent's permission options.

    Number keys pick an option; ``y`` picks the first "allow", ``n`` the first
    "reject" option; ``escape`` rejects once (or cancels if there is no such option).
    """

    DEFAULT_CSS = """
    PermissionScreen {
        align: center middle;
        #dialog {
            width: 90%;
            max-width: 140;
            height: auto;
            max-height: 90%;
            border: thick $warning;
            background: $surface;
            padding: 0 1;
        }
        #title { text-style: bold; color: $text-warning; margin: 0 0 1 0; }
        #description {
            height: auto; max-height: 12; color: $text-muted; margin: 0 0 1 0;
            padding: 0; background: transparent;
        }
        #details { height: auto; max-height: 24; margin: 0 0 1 0; }
        #details > Static { height: auto; }
        #details .detail-text { height: auto; color: $text-muted; }
        #details .detail-markdown { height: auto; margin: 0; padding: 0; background: transparent; }
        #options { height: auto; }
        #options Button { margin: 0 1 0 0; min-width: 12; }
        #options.-stacked { layout: vertical; }
        #options.-stacked Button {
            width: 100%; height: auto; margin: 0; content-align: left middle;
        }
    }
    """

    BINDINGS: ClassVar = [
        Binding("escape", "reject", "Reject", show=True),
        Binding("y", "pick_kind('allow')", "Allow", show=True),
        Binding("n", "pick_kind('reject')", "Reject", show=False),
        *(Binding(str(n), f"pick_index({n - 1})", show=False) for n in range(1, 10)),
        Binding("left,up", "app.focus_previous", show=False),
        Binding("right,down", "app.focus_next", show=False),
    ]

    def __init__(
        self,
        request: RequestPermissionRequest,
        cwd: str,
        diff_mode: DiffViewMode,
        *,
        tool_call: ToolCallEntry | None = None,
        state: SessionState | None = None,
    ) -> None:
        super().__init__()
        self.request = request
        self.cwd = cwd
        self.diff_mode: DiffViewMode = diff_mode
        self.tool_call = tool_call
        self.state = state

    def compose(self) -> ComposeResult:
        request = self.request
        with Vertical(id="dialog"):
            yield Static(Content(f"⚠ {request.title}"), id="title")
            if is_set(request.description) and request.description:
                yield AgentMarkdown(request.description, id="description")  # Markdown (ACP v2)
            with VerticalScroll(id="details"):
                yield from self._details()
            with Horizontal(id="options"):
                for index, option in enumerate(request.options, start=1):
                    yield self._button(index, option)

    def _button(self, index: int, option: PermissionOption) -> Button:
        variant = VARIANTS.get(option.kind, "default")
        return OptionButton(Content(f"{index} {option.name}"), option.option_id, variant=variant)

    def _details(self) -> ComposeResult:
        subject = self.request.subject
        match subject:
            case ToolCallPermissionSubject(tool_call=patch):
                entry = self.tool_call
                if entry is not None:
                    title = entry.display_title
                    kind = entry.kind
                    locations = entry.locations
                    content = entry.content
                    raw_input = entry.raw_input
                else:
                    title = (
                        patch.title if is_set(patch.title) and patch.title else patch.tool_call_id
                    )
                    kind = patch.kind if is_set(patch.kind) else None
                    locations = (
                        list(patch.locations) if is_set(patch.locations) and patch.locations else []
                    )
                    content = list(patch.content) if is_set(patch.content) and patch.content else []
                    raw_input = patch.raw_input if is_set(patch.raw_input) else None
                yield Static(
                    Content.assemble((tool_icon(kind) + " ", "bold $secondary"), (title, "bold"))
                )
                if locations:
                    lines = []
                    for loc in locations:
                        path = relative_display(loc.path, self.cwd)
                        line = loc.line if is_set(loc.line) and loc.line else None
                        lines.append(f"↳ {path}:{line}" if line else f"↳ {path}")
                    yield Static(Content("\n".join(lines)).stylize("$text-muted"))
                for item in content:
                    yield from self._content_widgets(item)
                if not content and raw_input is not None:
                    yield Static(Content(raw_json(raw_input)), classes="detail-text")
            case CommandPermissionSubject(command=command, cwd=cwd):
                yield Static(Content.assemble(("$ ", "bold $secondary"), (command, "bold")))
                yield Static(Content(f"in {cwd}").stylize("$text-muted"))
            case UnknownPermissionSubject(type=subject_type):
                yield Static(Content(f"unknown subject: {subject_type}").stylize("$text-muted"))
            case _:
                return

    def _content_widgets(self, item: ToolCallContent) -> ComposeResult:
        match item:
            case Diff():
                yield DiffView(item, self.cwd, self.diff_mode)
            case ToolContent(content=block):
                yield self._block_widget(block)
            case Terminal(terminal_id=terminal_id):
                terminal = self.state.terminals.get(terminal_id) if self.state is not None else None
                if terminal is not None:
                    if terminal.command:
                        yield Static(
                            Content.assemble(("$ ", "bold $secondary"), (terminal.command, "bold"))
                        )
                    else:
                        yield Static(Content(f"terminal: {terminal_id}").stylize("$text-muted"))
                    if terminal.cwd:
                        yield Static(Content(f"in {terminal.cwd}").stylize("$text-muted"))
                    if terminal.output:
                        yield _detail_text_widget(plain_text(bytes(terminal.output)))
                else:
                    yield Static(Content(f"terminal: {terminal_id}").stylize("$text-muted"))
            case SessionReference(session_id=session_id):
                child = self.state.subagents.get(session_id) if self.state is not None else None
                label = child.display_title if child is not None else session_id
                yield Static(Content(f"↳ session: {label}").stylize("$text-muted"))
            case _:
                yield Static(Content(raw_json(item.model_dump())), classes="detail-text")

    def _block_widget(self, block: ContentBlock) -> Widget:
        match block:
            case TextContent(text=text):
                return _detail_text_widget(text)
            case EmbeddedResource(resource=TextResourceContents(text=text)):
                return _detail_text_widget(text)
            case ImageContent():
                summary = f"[{describe_block(block, self.cwd)}]"
                return Static(Content(summary).stylize("$text-muted"))
            case _:
                if for_user(block):
                    return AgentMarkdown(
                        content_markdown([block], self.cwd), classes="detail-markdown"
                    )
                summary = f"[{describe_block(block, self.cwd)}]"
                return Static(Content(summary).stylize("$text-muted"))

    def _update_options_layout(self) -> None:
        options_box = self.query_one("#options", Horizontal)
        available = max(1, min(int(self.size.width * 0.9), 140) - 4)
        needed = (
            sum(
                max(12, Content(f"{i} {option.name}").cell_length + 2) + 1
                for i, option in enumerate(self.request.options, start=1)
            )
            - 1
        )
        options_box.set_class(needed > available, "-stacked")

    def on_mount(self) -> None:
        self._update_options_layout()
        buttons = self.query(Button)
        if buttons:
            buttons.first().focus()

    def on_resize(self) -> None:
        self._update_options_layout()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if isinstance(event.button, OptionButton):
            self.dismiss(selected(event.button.option_id))

    def action_pick_index(self, index: int) -> None:
        """Pick the option with this index."""
        if 0 <= index < len(self.request.options):
            self.dismiss(selected(self.request.options[index].option_id))

    def action_pick_kind(self, prefix: str) -> None:
        """Pick the first option whose kind starts with ``prefix`` (``allow`` / ``reject``)."""
        option = next((o for o in self.request.options if o.kind.startswith(prefix)), None)
        if option is not None:
            self.dismiss(selected(option.option_id))

    def action_reject(self) -> None:
        """Reject once if possible, else answer as cancelled."""
        option = next((o for o in self.request.options if o.kind == "reject_once"), None)
        self.dismiss(selected(option.option_id) if option is not None else cancelled())

    def cancel(self) -> None:
        """Close the dialog without a choice (the turn was cancelled)."""
        self.respond(cancelled())
