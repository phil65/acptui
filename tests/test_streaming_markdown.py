"""Streamed Markdown keeps code fences intact however the text arrives."""

from typing import TYPE_CHECKING

import pytest
from textual.app import App
from textual.widgets.markdown import MarkdownFence

from acptui.ui.widgets.blocks import StreamingMarkdown
from tests.test_app import until


if TYPE_CHECKING:
    from collections.abc import Iterator


TEXT = """\
Intro:

```python
x = 1
y = 2
```

Between.

```python
z = 3
```

End.
"""

CUTS = [TEXT.index("x = 1"), TEXT.index("Between"), TEXT.index("z = 3"), TEXT.index("End")]


class InitialApp(App[None]):
    """A streamed view created with part of the text."""

    def __init__(self, initial: str) -> None:
        super().__init__()
        self.initial = initial

    def compose(self) -> Iterator[StreamingMarkdown]:
        yield StreamingMarkdown(self.initial)


def _fences(app: App[None]) -> list[str]:
    return [fence.code for fence in app.query(MarkdownFence)]


@pytest.mark.parametrize("cut", CUTS)
async def test_initial_text_then_one_append(cut: int) -> None:
    # Created while a fence is open, the rest arrives at once (Textual's update/append
    # alone would drop the fence's opening line here)
    app = InitialApp(TEXT[:cut])
    async with app.run_test() as pilot:
        markdown = app.query_one(StreamingMarkdown)
        await markdown.sync(TEXT)
        await markdown.finish()
        await until(pilot, lambda: _fences(app) == ["x = 1\ny = 2", "z = 3"])
        assert markdown.source == TEXT


@pytest.mark.parametrize("cut", CUTS)
async def test_replacement_then_append(cut: int) -> None:
    app = InitialApp("Something else entirely.\n")
    async with app.run_test() as pilot:
        markdown = app.query_one(StreamingMarkdown)
        await markdown.sync(TEXT[:cut])  # Not an extension: replaces
        await markdown.sync(TEXT)
        await markdown.finish()
        await until(pilot, lambda: _fences(app) == ["x = 1\ny = 2", "z = 3"])


async def test_concurrent_syncs_keep_order() -> None:
    app = InitialApp("")
    async with app.run_test() as pilot:
        markdown = app.query_one(StreamingMarkdown)
        import asyncio

        words = TEXT.split(" ")
        await asyncio.gather(
            *(markdown.sync(" ".join(words[: index + 1])) for index in range(len(words)))
        )
        await markdown.finish()
        await until(pilot, lambda: _fences(app) == ["x = 1\ny = 2", "z = 3"])
        assert markdown.source == TEXT
