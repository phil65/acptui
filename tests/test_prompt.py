"""Building prompt content blocks from text and @-mentions."""

import os
import sys
from typing import TYPE_CHECKING

from aclientp.schema.v2 import (
    AudioContent,
    EmbeddedResource,
    ImageContent,
    ResourceLink,
    SkillReference,
    TextContent,
    TextResourceContents,
)
import pytest

from acptui.protocol.prompt import (
    PromptOptions,
    build_prompt,
    find_mentions,
)


if TYPE_CHECKING:
    from pathlib import Path


def test_find_mentions() -> None:
    text = r"look at @README.md, @src/main.py and @notes\ file.txt; mail me@example.com"
    assert find_mentions(text) == ["README.md", "src/main.py", "notes file.txt"]


def test_text_only_agent_gets_links(workdir: Path) -> None:
    blocks = build_prompt("explain @README.md @src", workdir, PromptOptions())

    assert isinstance(blocks[0], TextContent)
    assert blocks[0].text == "explain @README.md @src"
    readme, src = blocks[1:]
    assert isinstance(readme, ResourceLink)
    assert readme.uri == (workdir / "README.md").as_uri()
    assert readme.mime_type == "text/markdown"
    assert isinstance(src, ResourceLink)
    assert src.mime_type == "inode/directory"


def test_embedded_context_embeds_small_text_files(workdir: Path) -> None:
    blocks = build_prompt(r"read @notes\ file.txt", workdir, PromptOptions(embedded_context=True))

    embedded = blocks[1]
    assert isinstance(embedded, EmbeddedResource)
    assert isinstance(embedded.resource, TextResourceContents)
    assert embedded.resource.text == "some notes\n"


def test_images_are_attached_only_when_supported(workdir: Path) -> None:
    linked = build_prompt("see @image.png", workdir, PromptOptions(embedded_context=True))
    attached = build_prompt("see @image.png", workdir, PromptOptions(images=True))

    assert isinstance(linked[1], ResourceLink)
    assert isinstance(attached[1], ImageContent)
    assert attached[1].mime_type == "image/png"


def test_audio_is_attached_only_when_supported(workdir: Path) -> None:
    (workdir / "voice.wav").write_bytes(b"RIFF")
    blocks = build_prompt("hear @voice.wav", workdir, PromptOptions(audio=True))
    assert isinstance(blocks[1], AudioContent)
    assert isinstance(build_prompt("@voice.wav", workdir, PromptOptions())[1], ResourceLink)


def test_mentions_outside_cwd_or_missing_are_ignored(workdir: Path) -> None:
    blocks = build_prompt("@../etc/passwd @nope.txt", workdir, PromptOptions())
    assert len(blocks) == 1


def test_skills_become_skill_blocks(workdir: Path) -> None:
    options = PromptOptions(skills=frozenset({"review"}))
    blocks = build_prompt("/review the code", workdir, options)
    plain = build_prompt("/other thing", workdir, options)

    assert isinstance(blocks[0], SkillReference)
    assert blocks[0].name == "review"
    assert isinstance(blocks[1], TextContent)
    assert blocks[1].text == "the code"
    assert isinstance(plain[0], TextContent)
    assert plain[0].text == "/other thing"


def test_file_links_show_the_path_as_it_is(workdir: Path) -> None:
    from acptui.protocol.content import describe_block, relative_display

    blocks = build_prompt(r"read @notes\ file.txt", workdir, PromptOptions())
    size = (workdir / "notes file.txt").stat().st_size  # 12 B on Windows (CRLF)
    assert describe_block(blocks[1], workdir) == f"notes file.txt (notes file.txt, {size} B)"
    assert relative_display("file:///tmp/a%23b.txt", "/work") == "/tmp/a#b.txt"


def test_a_mention_of_an_unknown_user_is_text(workdir: Path) -> None:
    text = "ask @~no-such-user about it"
    assert build_prompt(text, workdir, PromptOptions()) == [TextContent(text=text)]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows guesses the user's directory")
def test_a_file_named_like_an_unknown_user(workdir: Path) -> None:
    (workdir / "~no-such-user").write_text("a file", encoding="utf-8")
    blocks = build_prompt("see @~no-such-user", workdir, PromptOptions())
    assert len(blocks) == 2


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX modes")
def test_an_unreadable_image_is_linked(workdir: Path) -> None:
    image = workdir / "image.png"
    image.chmod(0)
    try:
        blocks = build_prompt("see @image.png", workdir, PromptOptions(images=True))
    finally:
        image.chmod(0o644)
    assert isinstance(blocks[1], ResourceLink)  # raised PermissionError


def test_relative_display() -> None:
    from pathlib import Path

    from acptui.protocol.content import relative_display

    work = Path("/work").resolve()
    inside = work / "src" / "a b.py"
    assert relative_display(inside.as_uri(), work) == str(Path("src", "a b.py"))
    assert relative_display(str(inside), work) == str(Path("src", "a b.py"))
    outside = Path("/elsewhere/x.txt").resolve()
    assert relative_display(outside.as_uri(), work) == str(outside)
    assert relative_display("relative/x.txt", work) == "relative/x.txt"
    unc = relative_display("file://host/share/x.txt", work)  # a UNC path on Windows
    assert unc in {"host/share/x.txt", r"\\host\share\x.txt"}


def test_mentions_inside_backticks_quotes_bold_brackets_and_possessive(workdir: Path) -> None:
    """#53: @file wrapped in backticks, quotes, bold, brackets, or possessive still attaches."""
    code = workdir / "code.py"
    code.write_text("x = 1\n", encoding="utf-8")
    quoted_file = workdir / "it's.py"
    quoted_file.write_text("y = 2\n", encoding="utf-8")

    opts = PromptOptions(embedded_context=True)
    for sample in (
        "Look at `@code.py`",
        'Look at "@code.py"',
        "Look at '@code.py'",
        "Look at **@code.py**",
        "Look at [@code.py]",
        "Look at @code.py's tests",
    ):
        blocks = build_prompt(sample, workdir, opts)
        assert len(blocks) == 2, f"failed to attach for {sample!r}"
        assert isinstance(blocks[1], EmbeddedResource)
        assert blocks[1].resource.uri == code.as_uri()

    # A file whose name genuinely contains a quote is still matched first
    blocks = build_prompt("Check @it's.py", workdir, opts)
    assert len(blocks) == 2
    assert isinstance(blocks[1], EmbeddedResource)
    assert blocks[1].resource.uri == quoted_file.as_uri()
