"""Mermaid fences drawn as diagrams: closure, mode resolution, drawing, the fence widget."""

import faulthandler
import tempfile
from typing import TYPE_CHECKING, Any

from PIL import Image
import pytest
from textual.app import App
from textual.content import Content
from textual.widgets import Label, Static

from acptui.config import Settings
from acptui.ui.app import AcpTui
from acptui.ui.diagrams import (
    DiagramImage,
    DrawRequest,
    cached,
    diagram_mode,
    draw,
    draw_image,
    draw_text,
    fence_closed,
    images_installed,
    is_mermaid,
    resolve_mode,
    set_diagram_mode,
)
from acptui.ui.markdown import agent_parser
from acptui.ui.screens.settings import SettingsChanged, with_value
from acptui.ui.widgets.blocks import AgentMessageView, StreamingMarkdown
from acptui.ui.widgets.diagram import MermaidFence
from acptui.ui.widgets.image import prepare, resolved_image_mode
from tests.test_app import SIZE, connected, send, stop_reason, until


if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from textual.pilot import Pilot

    from acptui.config import AgentSpec, DiagramMode, ImageMode
    from acptui.ui.diagrams import DrawMode


FLOW = "flowchart LR\n    A[Start] --> B{Ok?}\n    B -->|yes| C[Done]\n"
SEQUENCE = "sequenceDiagram\n    A->>B: hello\n    B-->>A: hi\n"


@pytest.fixture(autouse=True)
def _diagram_mode() -> Iterator[None]:
    """Each test starts with ``auto`` and leaves it so (the mode is global, like images)."""
    set_diagram_mode("auto")
    yield
    set_diagram_mode("auto")
    prepare("auto")


def _fence(markdown: str) -> bool:
    tokens = [token for token in agent_parser().parse(markdown) if token.type == "fence"]
    assert len(tokens) == 1
    return fence_closed(tokens[0])


@pytest.mark.parametrize(
    ("markdown", "closed"),
    [
        ("text\n```mermaid\nA\nB\n```\nafter", True),
        ("```mermaid\nA\nB\n```", True),
        ("```mermaid\n```\n", True),
        ("```mermaid\r\nA\r\n```\r\n", True),
        ("```mermaid\nA\n\n\nB\n```\n", True),
        ("> ```mermaid\n> A\n> ```\n", True),
        ("- item\n  ```mermaid\n  A\n  ```\n", True),
        ("~~~mermaid\nA\n~~~~\n", True),
        ("```mermaid\nA\nB\n", False),
        ("```mermaid\nA\nB", False),
        ("```mermaid", False),
        ("```mermaid\n", False),
        ("```mermaid\nA\n``", False),
        ("````mermaid\nA\n```\n", False),
        ("> ```mermaid\n> A\n", False),
        ("- item\n  ```mermaid\n  A\n", False),
    ],
)
def test_fence_closure(markdown: str, closed: bool) -> None:
    assert _fence(markdown) is closed


def test_is_mermaid() -> None:
    assert is_mermaid("mermaid")
    assert is_mermaid("Mermaid title=x")
    assert not is_mermaid("")
    assert not is_mermaid("python")
    assert not is_mermaid("mermaidx")


@pytest.mark.parametrize(
    ("mode", "image_mode", "installed", "expected"),
    [
        ("auto", "tgp", True, "image"),
        ("auto", "sixel", True, "image"),
        ("auto", "halfcell", True, "text"),
        ("auto", "unicode", True, "text"),
        ("auto", "off", True, "text"),
        ("auto", "tgp", False, "text"),
        ("image", "halfcell", True, "image"),
        ("image", "tgp", False, "text"),
        ("image", "off", True, "text"),
        ("text", "tgp", True, "text"),
        ("source", "tgp", True, "source"),
        ("source", "halfcell", False, "source"),
    ],
)
def test_resolve_mode(
    mode: DiagramMode, image_mode: ImageMode, installed: bool, expected: DrawMode
) -> None:
    assert resolve_mode(mode, image_mode, installed=installed) == expected


def test_resolved_image_mode() -> None:
    prepare("sixel")
    assert resolved_image_mode() == "sixel"
    prepare("auto")  # Not a terminal here: textual-image falls back to half cells
    assert resolved_image_mode() in {"halfcell", "unicode"}


def test_text_drawing_uses_theme_colors() -> None:
    drawing = draw_text(FLOW)
    assert isinstance(drawing, Content)
    assert "Start" in drawing.plain
    assert "┌" in drawing.plain
    styles = {str(span.style) for span in drawing.spans}
    assert "$primary" in styles  # The boxes


def test_text_drawing_narrows_to_the_width() -> None:
    wide = "flowchart LR\n" + "\n".join(f"    N{i}[Node {i}] --> N{i + 1}" for i in range(6))
    natural = draw_text(wide)
    fitted = draw_text(wide, 60)
    assert isinstance(natural, Content)
    assert isinstance(fitted, Content)
    assert natural.cell_length > 60
    assert fitted.cell_length < natural.cell_length


def test_text_drawing_says_why_it_failed() -> None:
    assert draw_text("not a diagram") == (
        "Unknown diagram type 'not'. Start the diagram with its type, such as flowchart TD,"
        " sequenceDiagram or classDiagram."
    )
    assert draw_text("sankey-beta\na,b,1") == "termaid does not draw sankey diagrams."
    assert draw_text("") == "nothing to draw"


def test_text_drawings_do_not_overlap(monkeypatch: pytest.MonkeyPatch) -> None:
    """A message with two diagrams, drawn for the first time, draws one after the other.

    Two threads that import termaid's parsers at once can lose one import to a
    ``_DeadlockError``.
    """
    import threading
    import time

    import termaid

    real = termaid.render_styled
    running = most = 0

    def slow(*args: Any, **kwargs: Any) -> Any:
        nonlocal running, most
        running += 1
        most = max(most, running)
        time.sleep(0.05)
        try:
            return real(*args, **kwargs)
        finally:
            running -= 1

    monkeypatch.setattr(termaid, "render_styled", slow)
    threads = [threading.Thread(target=draw_text, args=(SEQUENCE,)) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert most == 1


def test_drawings_are_cached() -> None:
    request = DrawRequest.make(SEQUENCE + "%% cache\n", "text", width=80, dark=True)
    assert request == DrawRequest.make(SEQUENCE + "%% cache\n", "text", width=80, dark=False)
    assert cached(request) is None
    drawing = draw(request)
    assert cached(request) is drawing
    assert draw(request) is drawing


needs_images = pytest.mark.skipif(not images_installed(), reason="the diagrams extra")


@needs_images
def test_image_drawing() -> None:
    dark = draw_image(FLOW, dark=True)
    light = draw_image(FLOW, dark=False)
    assert isinstance(dark, DiagramImage)
    assert isinstance(light, DiagramImage)
    assert dark.image.mode == "RGBA"
    assert dark.image.width == round(dark.width * 2)
    assert dark.image.getpixel((0, 0)) == (0, 0, 0, 0)  # Transparent background
    assert dark.image.tobytes() != light.image.tobytes()  # The mermaid dark theme
    # A PNG of it decodes again
    import io

    buffer = io.BytesIO()
    dark.image.save(buffer, format="PNG")
    assert Image.open(io.BytesIO(buffer.getvalue())).size == dark.image.size


@needs_images
def test_image_drawing_says_why_it_failed() -> None:
    error = draw_image("flowchart TD\n  A -->", dark=False)
    assert isinstance(error, str)
    assert error.startswith("Diagram parse error")
    assert draw_image("not a diagram", dark=False) == "No Mermaid diagram type detected"


class MarkdownApp(App[None]):
    """One streamed Markdown view."""

    def compose(self) -> Iterator[StreamingMarkdown]:
        yield StreamingMarkdown("")


async def _fence_of(pilot: Pilot[None]) -> MermaidFence:
    """The (last) fence, once the streamed text shows one."""
    app = pilot.app
    await until(pilot, lambda: bool(app.query(MermaidFence)))
    return app.query(MermaidFence).last()


async def _shown(pilot: Pilot[None], fence: MermaidFence, shown: DrawMode) -> None:
    try:
        await until(pilot, lambda: fence.shown == shown)
    except TimeoutError:
        with tempfile.TemporaryFile("w+") as dump:  # Of one moment, unlike sys._current_frames()
            faulthandler.dump_traceback(dump)
            dump.seek(0)
            stacks = dump.read()
        later = ""
        try:
            await until(pilot, lambda: fence.shown == shown, timeout=10)
            later = "but it was shown after the dump; "
        except TimeoutError:
            pass
        note = fence.query_one(".diagram-note", Static).content
        pytest.fail(f"{fence.shown=}, not {shown}: {later}{note=} {fence.wanted()=}\n{stacks}")


async def test_a_diagram_is_drawn_once_its_fence_is_closed() -> None:
    app = MarkdownApp()
    async with app.run_test(size=SIZE) as pilot:
        markdown = app.query_one(StreamingMarkdown)
        text = "A diagram:\n\n```mermaid\n" + FLOW
        await markdown.sync(text)
        await pilot.pause(0.2)
        fence = await _fence_of(pilot)
        assert not fence.closed
        assert fence.wanted() == "source"
        assert fence.shown == "source"
        await markdown.sync(text + "``")
        await pilot.pause(0.2)
        assert fence.shown == "source"
        await markdown.sync(text + "```\n\nAfter it.")
        fence = await _fence_of(pilot)
        await _shown(pilot, fence, "text")
        label = str(fence.query_one("#code-content", Label).render())
        assert "Start" in label
        assert "-->" not in label
        assert "```mermaid" in markdown.source  # The source stays the Markdown


async def test_an_unclosed_fence_is_drawn_when_the_message_is_finished() -> None:
    app = MarkdownApp()
    async with app.run_test(size=SIZE) as pilot:
        markdown = app.query_one(StreamingMarkdown)
        await markdown.sync("```mermaid\n" + SEQUENCE)
        await pilot.pause(0.2)
        fence = await _fence_of(pilot)
        assert fence.shown == "source"
        await markdown.finish()
        await _shown(pilot, fence, "text")


async def test_errors_keep_the_source_with_a_note() -> None:
    app = MarkdownApp()
    async with app.run_test(size=SIZE) as pilot:
        markdown = app.query_one(StreamingMarkdown)
        await markdown.sync("```mermaid\nnot a diagram\n```\n")
        fence = await _fence_of(pilot)
        note = fence.query_one(".diagram-note", Static)
        await until(pilot, lambda: note.display)
        assert fence.shown == "source"
        assert "Unknown diagram type 'not'" in str(note.render())
        assert "not a diagram" in str(fence.query_one("#code-content", Label).render())


async def test_an_error_note_is_plain_text() -> None:
    """An error naming ``[/x]`` is shown as it is (it once crashed as bad Textual markup)."""
    app = MarkdownApp()
    async with app.run_test(size=SIZE) as pilot:
        markdown = app.query_one(StreamingMarkdown)
        await markdown.sync("```mermaid\n[/x] y\n```\n")
        fence = await _fence_of(pilot)
        note = fence.query_one(".diagram-note", Static)
        await until(pilot, lambda: note.display)
        assert "Unknown diagram type '[/x]'" in str(note.render())
        assert app.return_code is None


async def test_other_fences_and_the_source_mode_show_the_source() -> None:
    app = MarkdownApp()
    async with app.run_test(size=SIZE) as pilot:
        markdown = app.query_one(StreamingMarkdown)
        await markdown.sync("```python\nprint(1)\n```\n\n```mermaid\n" + FLOW + "```\n")
        await until(pilot, lambda: len(app.query(MermaidFence)) == 2)
        python, mermaid = list(app.query(MermaidFence))
        await _shown(pilot, mermaid, "text")
        assert not python.mermaid
        assert python.shown == "source"
        set_diagram_mode("source")
        mermaid.refresh_diagram()
        assert mermaid.shown == "source"
        assert "-->" in str(mermaid.query_one("#code-content", Label).render())


async def test_click_toggles_diagram_and_source() -> None:
    app = MarkdownApp()
    async with app.run_test(size=SIZE) as pilot:
        markdown = app.query_one(StreamingMarkdown)
        await markdown.sync("```mermaid\n" + FLOW + "```\n")
        fence = await _fence_of(pilot)
        await _shown(pilot, fence, "text")
        await pilot.click(fence)
        assert fence.show_source
        assert fence.shown == "source"
        note = fence.query_one(".diagram-note", Static)
        assert note.display
        await pilot.click(note)
        await _shown(pilot, fence, "text")
        assert not fence.show_source


@needs_images
async def test_image_mode_draws_an_image_on_the_fence_background() -> None:
    set_diagram_mode("image")
    prepare("halfcell")
    app = MarkdownApp()
    async with app.run_test(size=SIZE) as pilot:
        markdown = app.query_one(StreamingMarkdown)
        await markdown.sync("```mermaid\n" + FLOW + "```\n")
        fence = await _fence_of(pilot)
        await _shown(pilot, fence, "image")
        pixels = fence.query_one(".diagram-image")
        await until(pilot, lambda: pixels.size.width > 0)
        assert pixels.size.width <= fence.size.width
        assert not fence.query_one("#code-content", Label).display
        clear = Image.new("RGBA", (2, 2), (0, 0, 0, 0))
        assert fence._flatten(clear).getchannel("A").getextrema() == (255, 255)  # Opaque


async def test_demo_diagrams_render_as_text(demo_spec: AgentSpec, workdir: Path) -> None:
    app = AcpTui(Settings(images="halfcell", diagrams="auto"), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        screen = await connected(pilot, app)
        assert diagram_mode() == "auto"
        await send(pilot, "/diagram")
        await until(pilot, lambda: stop_reason(screen) == "end_turn")
        message = screen.query(AgentMessageView).last()

        def mermaid_fences() -> list[MermaidFence]:
            return [fence for fence in message.query(MermaidFence) if fence.mermaid]

        def all_shown(mode: str) -> bool:
            # Queried afresh each time: the message re-renders (e.g. at the end of the turn)
            # and replaces its fences, so kept references would never change (flaky in CI).
            fences = mermaid_fences()
            return len(fences) == 2 and all(fence.shown == mode for fence in fences)

        # The view renders behind the session state: wait for both fences, drawn as text
        await until(pilot, lambda: all_shown("text"))
        fences = mermaid_fences()
        drawn = [str(fence.query_one("#code-content", Label).render()) for fence in fences]
        assert "acptui" in drawn[0]
        assert "session/prompt" in drawn[1]
        assert "```mermaid\nsequenceDiagram" in message.source

        # The block cursor: d shows the sources, d again the diagrams
        conversation = screen.conversation
        await pilot.press("alt+up")
        assert conversation.block_cursor is message
        await pilot.press("d")
        assert all(fence.show_source and fence.shown == "source" for fence in mermaid_fences())
        await pilot.press("d")
        await until(pilot, lambda: all_shown("text"))

        # The setting applies at once
        app.post_message(
            SettingsChanged(with_value(app.settings, "diagrams", "source"), "diagrams")
        )
        await until(pilot, lambda: all_shown("source"))
        assert diagram_mode() == "source"
