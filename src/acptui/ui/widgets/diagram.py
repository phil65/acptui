"""The fence of agent Markdown: ```` ```mermaid ```` fences are drawn as diagrams.

:class:`MermaidFence` replaces Textual's ``MarkdownFence`` in
:class:`~acptui.ui.markdown.AgentMarkdown`. A fence that is not Mermaid stays a highlighted
code block. A Mermaid fence shows its source until it is complete (the closing marker
arrived, or the message is finished: a diagram is never drawn half-written), then the
diagram, drawn in a worker thread (see :mod:`acptui.ui.diagrams`). If it cannot be drawn,
the source stays, with a line saying why. A click on the diagram (or ``d`` on the block)
shows the source again; copying the block always gives the Markdown source.
"""

import asyncio
from typing import TYPE_CHECKING

from textual.content import Content
from textual.events import Click, Resize  # noqa: TC002 - Textual reads handler signatures
from textual.widgets import Label, Static
from textual.widgets.markdown import MarkdownFence

from acptui.ui.diagrams import (
    DiagramImage,
    DrawRequest,
    cached,
    diagram_mode,
    draw,
    fence_closed,
    is_mermaid,
    resolve_mode,
)
from acptui.ui.widgets.image import image_mode, image_widget, resolved_image_mode


if TYPE_CHECKING:
    from markdown_it.token import Token
    from PIL.Image import Image as PILImage
    from textual.app import ComposeResult
    from textual.color import Color
    from textual.widget import Widget
    from textual.widgets import Markdown
    from textual.widgets.markdown import MarkdownBlock

    from acptui.ui.diagrams import Drawing, DrawMode


MAX_IMAGE_ROWS = 60
"""Diagram images are drawn at most this many rows high."""

TEXT_MARGIN = 4
"""Columns of the fence that a text drawing leaves free (the code's padding)."""


def image_cells(diagram: DiagramImage, max_columns: int) -> tuple[int, int]:
    """Columns and rows for a diagram image: its natural size, at most ``max_columns`` wide."""
    from textual_image._terminal import get_cell_size  # cached by the probe

    cell = get_cell_size()
    cell_width, cell_height = max(cell.width, 1), max(cell.height, 1)
    columns = max(1, min(max_columns, round(diagram.width / cell_width)))
    rows = max(1, round(columns * diagram.height / diagram.width * cell_width / cell_height))
    if rows > MAX_IMAGE_ROWS:
        columns = max(1, round(columns * MAX_IMAGE_ROWS / rows))
        rows = MAX_IMAGE_ROWS
    return columns, rows


class MermaidFence(MarkdownFence):
    """A code fence; Mermaid fences are drawn as diagrams."""

    DEFAULT_CSS = """
    MermaidFence {
        & > .diagram-note { color: $text-muted; padding: 0 2 1 2; width: auto; }
        & > .diagram-image { margin: 1 2; }
    }
    """

    def __init__(self, markdown: Markdown, token: Token, code: str) -> None:
        super().__init__(markdown, token, code)
        self.closed = fence_closed(token)
        """Whether the fence has its closing marker (else it is still being written)."""
        self.show_source = False
        """The user chose to see the source instead of the diagram."""
        self.shown: DrawMode = "source"
        """What is shown."""
        self._shown_request: DrawRequest | None = None
        self._shown_background: Color | None = None
        self._pending: DrawRequest | None = None
        self._image: Widget | None = None

    @property
    def mermaid(self) -> bool:
        """Whether this is a Mermaid fence."""
        return is_mermaid(self.lexer)

    def compose(self) -> ComposeResult:
        yield from super().compose()
        note = Static(classes="diagram-note")
        note.display = False
        yield note

    def on_mount(self) -> None:
        if self.mermaid:
            self.refresh_diagram()

    def on_resize(self, event: Resize) -> None:
        if self.mermaid:
            self.refresh_diagram()

    def _copy_context(self, block: MarkdownBlock) -> None:
        if isinstance(block, MermaidFence):
            self.closed = block.closed
        super()._copy_context(block)

    def set_content(self, content: Content) -> None:
        if self.mermaid or self.shown != "source":
            self._content = content
            self.refresh_diagram()
        else:  # Any other code: as Textual shows it
            super().set_content(content)

    def _complete(self) -> bool:
        """Whether the fence is complete: closed, or its message is finished."""
        from acptui.ui.markdown import AgentMarkdown

        markdown = self._markdown
        return self.closed or not isinstance(markdown, AgentMarkdown) or markdown.final

    def wanted(self) -> DrawMode:
        """What should be shown now."""
        if not self.mermaid or self.show_source or not self._complete():
            return "source"
        return resolve_mode(diagram_mode(), resolved_image_mode())

    def toggle_source(self) -> None:
        """Show the source instead of the diagram, or the diagram again."""
        self.show_source = not self.show_source
        self.refresh_diagram()

    def refresh_diagram(self) -> None:
        """Show what the fence should show now: the source, or the (cached) drawing."""
        if not self.is_mounted:
            return
        mode = self.wanted()
        if mode == "source":
            self._pending = None
            note = ""
            if self.mermaid and self.show_source:
                note = "Mermaid source: click here or press d (on the block) for the diagram"
            self._show_source(note)
            return
        width = self.size.width
        if width <= 0:
            return  # Not laid out yet: on_resize comes
        request = DrawRequest.make(
            self.code, mode, width=max(width - TEXT_MARGIN, 20), dark=self.app.current_theme.dark
        )
        if request == self._shown_request and self._shown_background == self._background():
            if self._image is not None and (drawing := cached(request)) is not None:
                self._size_image(drawing)
            return
        if (drawing := cached(request)) is not None:
            self._show(request, drawing)
        elif request != self._pending:
            self._pending = request
            self.run_worker(self._draw(request), group="diagram", exclusive=True)

    async def _draw(self, request: DrawRequest) -> None:
        drawing = await asyncio.to_thread(draw, request)
        if self._pending == request:
            self._pending = None
            self._show(request, drawing)

    def _show(self, request: DrawRequest, drawing: Drawing) -> None:
        if isinstance(drawing, str):
            self._show_source(f"Mermaid diagram not drawn: {drawing}")
            self._shown_request = request
            return
        label = self._label()
        note = self.query_one(".diagram-note", Static)
        note.display = False
        self._remove_image()
        if isinstance(drawing, DiagramImage):
            label.display = False
            columns, rows = image_cells(drawing, self._image_columns())
            self._image = image_widget(
                self._flatten(drawing.image), image_mode(), (columns, rows), classes="diagram-image"
            )
            self.mount(self._image, before=note)
            self.shown = "image"
        else:
            label.display = True
            label.update(drawing)
            self.shown = "text"
        self._shown_request = request
        self._shown_background = self._background()

    def _show_source(self, note: str) -> None:
        self._shown_request = None
        self._remove_image()
        label = self._label()
        label.display = True
        label.update(self._content)
        note_widget = self.query_one(".diagram-note", Static)
        note_widget.update(Content(note))
        note_widget.display = bool(note)
        self.shown = "source"

    def _background(self) -> Color | None:
        """The color transparent image pixels get (``None``: kept, kitty draws them)."""
        if self.wanted() != "image" or resolved_image_mode() == "tgp":
            return None
        return self.background_colors[1]

    def _flatten(self, image: PILImage) -> PILImage:
        """The image on the fence's background: half cells and Sixel have no transparency."""
        background = self._background()
        if background is None:
            return image
        from PIL import Image

        r, g, b = background.rgb
        return Image.alpha_composite(Image.new("RGBA", image.size, (r, g, b, 255)), image)

    def _label(self) -> Label:
        return self.query_one("#code-content", Label)

    def _image_columns(self) -> int:
        return max(self.size.width - TEXT_MARGIN, 10)

    def _size_image(self, drawing: Drawing) -> None:
        if self._image is None or not isinstance(drawing, DiagramImage):
            return
        columns, rows = image_cells(drawing, self._image_columns())
        self._image.styles.width = columns
        self._image.styles.height = rows

    def _remove_image(self) -> None:
        if self._image is not None:
            self._image.remove()
            self._image = None

    def on_click(self, event: Click) -> None:
        """A click on the diagram shows the source; on the note under the source, the diagram."""
        if not self.mermaid:
            return
        note = self.query_one(".diagram-note", Static)
        if self.shown != "source" or (self.show_source and event.widget is note):
            event.stop()
            self.toggle_source()
