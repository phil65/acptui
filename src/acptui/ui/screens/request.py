"""The base of dialogs that answer an agent request (permission, elicitation)."""

from typing import TYPE_CHECKING, ClassVar

from textual.binding import Binding
from textual.screen import ModalScreen


if TYPE_CHECKING:
    from collections.abc import Callable


class RequestDialog[T](ModalScreen[T]):
    """A dialog answering one agent request; ``SessionScreen._ask`` shows it.

    The user answers with :meth:`dismiss`, which only works while the dialog is on top
    (Textual's ``dismiss`` pops the top screen of the shown tab, whichever it is). The
    answer may also come from elsewhere: the agent withdrew or completed the request, or
    went away. :meth:`respond` then answers at once and closes the dialog without
    touching other screens: right away if it is on top, else once it is on top again
    (another screen over it, or its tab is in the background).
    """

    BINDINGS: ClassVar = [
        Binding("alt+left", "app.next_tab(-1)", show=False),
        Binding("alt+right", "app.next_tab(1)", show=False),
        Binding("ctrl+s", "app.sessions", show=False),
        Binding("ctrl+t", "app.new_tab", show=False),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.responder: Callable[[T], None] | None = None
        """Takes the answer (set by the session screen; the push callback otherwise)."""
        self._response: tuple[T] | None = None
        self._closing_dialog = False

    def respond(self, result: T) -> None:
        """Answer without the user and close the dialog."""
        if self._response is not None:
            return
        self._response = (result,)
        if self.responder is not None:
            self.responder(result)
        self._close_dialog()

    def _close_dialog(self) -> None:
        if self._response is not None and not self._closing_dialog and self.is_active:
            self._closing_dialog = True
            self.dismiss(self._response[0])

    def on_screen_resume(self) -> None:
        self._close_dialog()
