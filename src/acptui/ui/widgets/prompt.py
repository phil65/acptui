"""The prompt: a multi-line editor with ``/command`` and ``@path`` completion and history."""

from typing import TYPE_CHECKING, ClassVar

from textual.binding import Binding
from textual.content import Content
from textual.events import Key  # noqa: TC002
from textual.message import Message
from textual.widgets import OptionList, TextArea
from textual.widgets.option_list import Option

from acptui.completion import Completion, complete_command, complete_path, completion_context
from acptui.ui.markdown import summary_markdown


if TYPE_CHECKING:
    from pathlib import Path

    from aclientp.schema.v2 import AvailableCommand

    from acptui.completion import CompletionContext


def completion_prompt(completion: Completion) -> Content:
    """The list entry of a candidate: its label and its (Markdown or plain) detail."""
    label = Content(completion.label).stylize("bold")
    for position in completion.highlights:
        label = label.stylize("$text-accent underline", position, position + 1)
    if not completion.detail:
        return label
    detail = (
        summary_markdown(completion.detail) if completion.markdown else Content(completion.detail)
    )
    return Content.assemble(label, "  ", detail.stylize_before("$text-muted"))


class CompletionList(OptionList):
    """Completion candidates, shown above the prompt."""

    DEFAULT_CSS = """
    CompletionList {
        height: auto;
        max-height: 8;
        border: none;
        padding: 0;
        background: $panel;
        display: none;
        &.-visible { display: block; }
    }
    """

    def __init__(self) -> None:
        super().__init__(id="completions")
        self.completions: list[Completion] = []
        self.can_focus = False

    def show(self, completions: list[Completion]) -> None:
        """Show candidates (or hide when there are none)."""
        self.completions = completions
        self.clear_options()
        self.add_options(Option(completion_prompt(c)) for c in completions)
        self.set_class(bool(completions), "-visible")
        if completions:
            self.highlighted = 0

    def hide(self) -> None:
        """Hide the list."""
        self.completions = []
        self.set_class(False, "-visible")

    @property
    def is_shown(self) -> bool:
        """Whether candidates are shown."""
        return self.has_class("-visible")

    @property
    def selected(self) -> Completion | None:
        """The highlighted candidate."""
        index = self.highlighted
        if index is None or not (0 <= index < len(self.completions)):
            return None
        return self.completions[index]


class PromptInput(TextArea):
    """Where the user types. ``enter`` sends, ``shift+enter`` / ``ctrl+j`` add a line."""

    DEFAULT_CSS = """
    PromptInput {
        height: auto;
        min-height: 3;
        max-height: 10;
        border: tall $primary 50%;
        &:focus { border: tall $primary; }
        &.-disabled { border: tall $panel; }
        &.-shell { border: tall $warning 50%; }
        &.-shell:focus { border: tall $warning; }
    }
    """

    SHELL_PLACEHOLDER = "Shell command  (esc: back to the agent, ctrl+c: interrupt)"

    BINDINGS: ClassVar = [
        Binding("ctrl+j,shift+enter,alt+enter", "newline", "New line", show=False),
    ]

    class Submitted(Message):
        """The user sent the prompt (``shell``: a command for shell mode).

        ``queue``: sent with ``tab`` while the agent works, to wait for the next turn.
        """

        def __init__(self, text: str, *, shell: bool = False, queue: bool = False) -> None:
            super().__init__()
            self.text = text
            self.shell = shell
            self.queue = queue

    class InterruptShell(Message):
        """``ctrl+c`` in shell mode: interrupt the running command."""

    def __init__(self, cwd: Path) -> None:
        super().__init__(
            "",
            soft_wrap=True,
            tab_behavior="focus",
            show_line_numbers=False,
            highlight_cursor_line=False,
            placeholder="Message the agent  (/ commands, @ files, shift+enter: new line)",
            id="prompt",
        )
        self.cwd = cwd
        self.commands: list[AvailableCommand] = []
        self.prompt_history: list[str] = []
        self.shell_history: list[str] = []
        self.shell_mode = False
        """Whether the prompt takes a shell command (``!`` or ``$`` on an empty prompt)."""
        self._history_index: int | None = None
        # Edits per history position (len(history) holds the unfinished draft).
        self._history_edits: dict[int, str] = {}
        self._recalled: str | None = None
        """Text just loaded from history (suppresses completion popup until edited)."""
        self._completion_context: CompletionContext | None = None
        self.completion_list: CompletionList | None = None
        self._default_placeholder = str(self.placeholder)
        self._suggestion = ""
        self._busy_hint = ""
        self.queue_available = False
        """Whether ``tab`` queues the prompt (the agent is working and can queue)."""

    @property
    def suggestion(self) -> str:
        """The agent's suggested next prompt (``tab`` on an empty prompt takes it)."""
        return self._suggestion

    @suggestion.setter
    def suggestion(self, text: str) -> None:
        self._suggestion = text
        self._update_placeholder()

    @property
    def busy_hint(self) -> str:
        """Keys for sending while the agent works (``enter: steer, tab: queue``), or empty."""
        return self._busy_hint

    @busy_hint.setter
    def busy_hint(self, text: str) -> None:
        if text != self._busy_hint:
            self._busy_hint = text
            self._update_placeholder()

    def _update_placeholder(self) -> None:
        if self.shell_mode:
            self.placeholder = self.SHELL_PLACEHOLDER
        elif self._busy_hint:
            self.placeholder = Content(f"Agent working  ({self._busy_hint})")
        elif self._suggestion:
            first_line = self._suggestion.splitlines()[0]
            self.placeholder = Content(f"{first_line}  (tab: use suggestion)")  # agent text
        else:
            self.placeholder = self._default_placeholder

    def set_shell_mode(self, on: bool) -> None:
        """Switch between messages for the agent and shell commands."""
        self.shell_mode = on
        self.set_class(on, "-shell")
        self._history_index = None
        self._history_edits.clear()
        self._recalled = None
        if on and self.completion_list is not None:
            self.completion_list.hide()
        self._update_placeholder()

    @property
    def _history(self) -> list[str]:
        return self.shell_history if self.shell_mode else self.prompt_history

    # --- Completion -----------------------------------------------------------------

    def _update_completions(self) -> None:
        if self.completion_list is None:
            return
        if self.shell_mode:
            self.completion_list.hide()
            return
        row, column = self.cursor_location
        line = self.document.get_line(row)[:column]
        context = completion_context(line, row)
        self._completion_context = context
        if context is None:
            self.completion_list.hide()
            return
        if context.kind == "command":
            completions = complete_command(context.token, self.commands)
        else:
            completions = complete_path(context.token, self.cwd)
        self.completion_list.show(completions)

    def _accept_completion(self) -> bool:
        completion_list = self.completion_list
        if completion_list is None or not completion_list.is_shown:
            return False
        selected = completion_list.selected
        context = self._completion_context
        if selected is None or context is None:
            return False
        row, column = self.cursor_location
        is_dir = selected.insert.endswith("/")
        # A finished completion ends with a space, which ends the completion context.
        insert = (
            selected.insert if is_dir or selected.insert.endswith(" ") else selected.insert + " "
        )
        self.replace(insert, (row, context.start), (row, column))
        return True

    def _completion_is_typed(self) -> bool:
        """Whether the highlighted completion is exactly what was typed (enter then sends)."""
        selected = self.completion_list.selected if self.completion_list is not None else None
        context = self._completion_context
        return (
            selected is not None
            and context is not None
            and selected.insert.strip() == context.token
        )

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        if self._recalled is not None:
            if self.text == self._recalled:
                if self.completion_list is not None:
                    self.completion_list.hide()
                return
            self._recalled = None
        self._update_completions()

    def action_newline(self) -> None:
        """Insert a line break."""
        self.insert("\n")

    # --- Keys -----------------------------------------------------------------------

    async def _on_key(self, event: Key) -> None:  # noqa: PLR0911
        completion_list = self.completion_list
        popup = completion_list is not None and completion_list.is_shown
        if self._shell_key(event):
            return
        match event.key:
            case "enter":
                event.stop()
                event.prevent_default()
                if popup and not self._completion_is_typed() and self._accept_completion():
                    return
                self._submit()
                return
            case "tab" if (
                self.queue_available and not popup and self.text.strip() and not self.shell_mode
            ):
                event.stop()
                event.prevent_default()
                self._submit(queue=True)
                return
            case "tab" if not popup and not self.text and self._suggestion and not self.shell_mode:
                event.stop()
                event.prevent_default()
                self.load_text(self._suggestion)
                self.move_cursor(self.document.end)
                return
            case "tab" if popup:
                event.stop()
                event.prevent_default()
                self._accept_completion()
                return
            case "up" if popup and completion_list is not None:
                event.stop()
                event.prevent_default()
                completion_list.action_cursor_up()
                return
            case "down" if popup and completion_list is not None:
                event.stop()
                event.prevent_default()
                completion_list.action_cursor_down()
                return
            case "escape" if popup and completion_list is not None:
                event.stop()
                event.prevent_default()
                completion_list.hide()
                return
            case "up" if self._history and self._cursor_row() == 0:
                event.stop()
                event.prevent_default()
                self._history_step(-1)
                return
            case "down" if (
                self._history_index is not None
                and self._cursor_row() == self.wrapped_document.height - 1
            ):
                event.stop()
                event.prevent_default()
                self._history_step(1)
                return
        await super()._on_key(event)

    def _shell_key(self, event: Key) -> bool:
        """Keys of shell mode: ``!`` / ``$`` to enter it, ``esc`` / ``backspace`` to leave."""
        enter = event.character in {"!", "$"} and not self.text and not self.shell_mode
        leave = self.shell_mode and (
            event.key == "escape" or (event.key == "backspace" and not self.text)
        )
        interrupt = (
            self.shell_mode and event.key == "ctrl+c" and self.selection.start == self.selection.end
        )
        if not (enter or leave or interrupt):
            return False
        event.stop()
        event.prevent_default()
        if interrupt:
            self.post_message(self.InterruptShell())
        else:
            self.set_shell_mode(enter)
        return True

    def _cursor_row(self) -> int:
        """The visual line the cursor is in (a wrapped line has several)."""
        return self.wrapped_document.location_to_offset(self.cursor_location).y

    def _history_step(self, step: int) -> None:
        history = self._history
        pos = len(history) if self._history_index is None else self._history_index
        self._history_edits[pos] = self.text
        new_pos = pos + step
        if new_pos >= len(history):
            self._history_index = None
            target = self._history_edits.get(len(history), "")
        else:
            self._history_index = max(0, new_pos)
            target = self._history_edits.get(self._history_index, history[self._history_index])
        self._recalled = target
        self.load_text(target)
        self.move_cursor(self.document.end)

    def _submit(self, *, queue: bool = False) -> None:
        text = self.text.strip()
        if not text:
            return
        history = self._history
        if not history or history[-1] != text:
            history.append(text)
        self._history_index = None
        self._history_edits.clear()
        self._recalled = None
        if self.completion_list is not None:
            self.completion_list.hide()
        self.post_message(self.Submitted(text, shell=self.shell_mode, queue=queue))
