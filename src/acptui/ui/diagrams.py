"""Mermaid diagrams in agent Markdown: when to draw them, and drawing them.

A ```` ```mermaid ```` fence is drawn as

- **text** with `termaid <https://pypi.org/project/termaid/>`_ (box drawing, colored with
  the app theme's variables, so a theme change needs no new drawing), or
- an **image** with `merman <https://pypi.org/project/merman/>`_ (mermaid's own layout,
  ported to Rust; SVG in the mermaid ``dark`` or ``default`` theme) rasterized by
  `novasvg <https://pypi.org/project/novasvg/>`_ (the ``diagrams`` extra).

The setting ``diagrams`` (:data:`~acptui.config.DiagramMode`) and the way images are
drawn decide which (:func:`resolve_mode`). Drawings are cached by
:class:`DrawRequest`, so a Markdown view that is rebuilt (streaming, a theme change, a
resize) does not draw again. Drawing runs in a worker thread (:func:`draw`); nothing
here needs the event loop.
"""

import atexit
from collections import OrderedDict
from dataclasses import dataclass
import functools
import importlib.util
import json
import threading
from typing import TYPE_CHECKING, Literal

from textual.content import Content


if TYPE_CHECKING:
    from collections.abc import Callable

    from markdown_it.token import Token
    from merman import Merman
    from PIL.Image import Image as PILImage
    from termaid.output.styled import StyledDocument

    from acptui.config import DiagramMode, ImageMode


DrawMode = Literal["image", "text", "source"]
"""How one diagram is shown."""

MAX_PIXELS = 1600
"""Diagram images are rasterized at twice their size, but at most this many pixels wide."""

_mode: DiagramMode = "auto"


def set_diagram_mode(mode: DiagramMode) -> None:
    """Set how diagrams are drawn (the ``diagrams`` setting)."""
    global _mode
    _mode = mode


def diagram_mode() -> DiagramMode:
    """The mode set with :func:`set_diagram_mode`."""
    return _mode


def is_mermaid(info: str) -> bool:
    """Whether a fence's info string names Mermaid (```` ```mermaid ````)."""
    words = info.split()
    return bool(words) and words[0].lower() == "mermaid"


def fence_closed(token: Token) -> bool:
    """Whether a fence token has its closing marker.

    markdown-it also makes a fence of one that is still open at the end of the text
    (an agent still writing it). A closed fence spans its content lines plus the opening
    and the closing line; an open one has no closing line.
    """
    if token.map is None:
        return True
    start, end = token.map
    content = token.content
    lines = content.count("\n") + (1 if content and not content.endswith("\n") else 0)
    return end - start >= lines + 2


@functools.cache
def images_installed() -> bool:
    """Whether the ``diagrams`` extra (merman and novasvg) is installed."""
    return all(importlib.util.find_spec(name) is not None for name in ("merman", "novasvg"))


def resolve_mode(
    mode: DiagramMode, image_mode: ImageMode, *, installed: bool | None = None
) -> DrawMode:
    """How to show a diagram.

    Args:
        mode: The ``diagrams`` setting.
        image_mode: How images are drawn, ``auto`` resolved (see
            :func:`~acptui.ui.widgets.image.resolved_image_mode`).
        installed: Whether the ``diagrams`` extra is installed (default: look).

    ``auto`` draws an image when the terminal shows real pixels (kitty graphics or
    Sixel) and the extra is installed, text otherwise; ``image`` draws an image in any
    image mode but ``off``, text without the extra.
    """
    if mode in {"source", "text"}:
        return mode
    if installed is None:
        installed = images_installed()
    if not installed or image_mode == "off":
        return "text"
    if mode == "image" or image_mode in {"tgp", "sixel"}:
        return "image"
    return "text"


@dataclass(frozen=True)
class DrawRequest:
    """A drawing to make: the key of the cache."""

    source: str
    """The Mermaid source."""
    mode: Literal["image", "text"]
    width: int = 0
    """Columns a text drawing should fit in (0 for images: they are scaled)."""
    dark: bool = False
    """The dark mermaid theme (images only: text uses the app theme's colors)."""

    @classmethod
    def make(
        cls, source: str, mode: Literal["image", "text"], *, width: int, dark: bool
    ) -> DrawRequest:
        """A request with only what matters for ``mode`` (so equal drawings share a key)."""
        if mode == "text":
            return cls(source, mode, width=width)
        return cls(source, mode, dark=dark)


@dataclass(frozen=True)
class DiagramImage:
    """A diagram drawn as an image."""

    image: PILImage
    width: float
    """Its natural width (in CSS pixels, before scaling for sharpness)."""
    height: float


Drawing = Content | DiagramImage | str
"""A text drawing, an image, or why the diagram could not be drawn."""

CACHE_SIZE = 64

_cache: OrderedDict[DrawRequest, Drawing] = OrderedDict()
_cache_lock = threading.Lock()


def cached(request: DrawRequest) -> Drawing | None:
    """The drawing for ``request`` if it was drawn already."""
    with _cache_lock:
        drawing = _cache.get(request)
        if drawing is not None:
            _cache.move_to_end(request)
        return drawing


def draw(request: DrawRequest) -> Drawing:
    """Draw (or take from the cache); slow the first time, call it in a thread."""
    if (drawing := cached(request)) is not None:
        return drawing
    if request.mode == "text":
        drawing = draw_text(request.source, request.width)
    else:
        drawing = draw_image(request.source, dark=request.dark)
    with _cache_lock:
        _cache[request] = drawing
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    return drawing


# --- Text (termaid) -----------------------------------------------------------------

_SECTION_COLORS = ("$primary", "$secondary", "$accent", "$success", "$warning", "$error")

_STYLES = {
    "node": "$primary",
    "label": "$foreground",
    "bold_label": "bold $foreground",
    "italic_label": "italic $foreground",
    "edge": "$foreground-muted",
    "arrow": "$accent",
    "edge_label": "$text-secondary",
    "subgraph": "$secondary",
    "subgraph_label": "bold $secondary",
}


def _style(key: str) -> str:
    """The Content style of one of termaid's style keys (see ``termaid.output.styled``)."""
    if (style := _STYLES.get(key)) is not None:
        return style
    kind, _, rest = key.partition(":")
    if kind in {"section", "sectionfg"}:
        index = rest.split(":", 1)[0]
        number = int(index) if index.isdigit() else 0
        return _SECTION_COLORS[number % len(_SECTION_COLORS)]
    if kind in {"class", "nodestyle"}:  # The diagram's own colors are not used
        return _STYLES["label"] if rest.endswith(":text") else _STYLES["node"]
    if kind == "linkstyle":
        return _STYLES["edge"]
    return ""


def styled_content(document: StyledDocument) -> Content:
    """The styled lines of termaid as ``Content``, colored with theme variables."""
    lines = [
        Content.assemble(*((chunk["text"], _style(chunk["style"])) for chunk in line))
        for line in document["lines"]
    ]
    return Content("\n").join(lines)


def _plain(document: StyledDocument) -> str:
    return "\n".join("".join(chunk["text"] for chunk in line) for line in document["lines"])


_text_lock = threading.Lock()
"""One text drawing at a time. termaid imports its parsers on first use: two threads
doing that at once (a message with two diagrams) can make Python give up one of the
imports with a ``_DeadlockError``, which would be shown, and cached, as the diagram's
error. Nothing is lost: the drawing is pure Python, so threads don't speed it up."""


def draw_text(source: str, width: int = 0) -> Content | str:
    """``source`` drawn with box characters, or why it cannot be drawn.

    Wider than ``width`` columns (if given), the drawing is made narrower: less space
    between and inside the boxes, then labels wrapped at word boundaries. What still
    does not fit is left wider (the fence scrolls).
    """
    with _text_lock:
        import termaid
        from termaid.utils import fit_to_width

        def render(
            *, gap: int = 4, padding_x: int = 4, max_label_width: int | None = None
        ) -> StyledDocument:
            return termaid.render_styled(
                source, gap=gap, padding_x=padding_x, max_label_width=max_label_width
            )

        try:
            document = render()
            if width > 0:
                fit: Callable[..., StyledDocument] = fit_to_width
                document = fit(render, document, width, plain=_plain)
        except Exception as exc:  # noqa: BLE001 - a bad diagram must not break the view
            return f"{type(exc).__name__}: {exc}".strip(": ")
        if not document["lines"]:
            return termaid.type_problem(source) or "nothing to draw"
        return styled_content(document)


# --- Images (merman + novasvg) ------------------------------------------------------

_engine_lock = threading.Lock()


@functools.cache
def _merman() -> Merman:
    import merman

    atexit.register(_merman.cache_clear)  # Freed while its native library is still loaded
    return merman.Merman()


def draw_image(source: str, *, dark: bool) -> DiagramImage | str:
    """``source`` drawn as an image (transparent background), or why it cannot be."""
    try:
        import merman
        import novasvg
        from PIL import Image
    except ImportError:
        return "the diagrams extra is not installed"
    engine = _merman()
    options = json.dumps({"version": 4, "site_config": {"theme": "dark" if dark else "default"}})
    try:
        with _engine_lock:
            svg = engine.render_svg(source, options)
    except merman.MermanError as exc:
        message = exc.message if isinstance(exc, merman.MermanError.Binding) else str(exc)
        return message.splitlines()[0] if message else type(exc).__name__
    try:
        document = novasvg.Document.load_from_data(svg)
        width, height = document.width, document.height
        if width <= 0 or height <= 0:
            return "the diagram is empty"
        scale = min(2.0, MAX_PIXELS / width)
        bitmap = document.render_to_bitmap(
            max(1, round(width * scale)), max(1, round(height * scale)), 0
        )
        if bitmap.is_null():
            return "cannot rasterize the diagram"
        image = Image.frombytes("RGBA", (bitmap.width, bitmap.height), bitmap.tobytes())
    except Exception as exc:  # noqa: BLE001 - a bad SVG must not break the view
        return f"cannot rasterize the diagram: {exc}"
    return DiagramImage(image, width, height)
