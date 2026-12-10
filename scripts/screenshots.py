"""Regenerate the SVG screenshots in docs/images with the demo agent.

Run: uv run python scripts/screenshots.py
"""

import asyncio
import os
from pathlib import Path
import shutil
import sys
import tempfile

from acptui.config import BUILTIN_AGENTS, Settings
from acptui.ui.app import AcpTui
from acptui.ui.screens.dialogs import ConfigScreen
from acptui.ui.screens.elicitation import FormElicitationScreen
from acptui.ui.screens.permission import PermissionScreen
from acptui.ui.screens.picker import AgentPicker
from acptui.ui.screens.session import SessionScreen
from acptui.ui.widgets.blocks import AgentMessageView, PlanView, SubagentView
from acptui.ui.widgets.diagram import MermaidFence
from acptui.ui.widgets.image import ImageView


OUT = Path(__file__).parent.parent / "docs" / "images"


def _save(app: AcpTui, name: str) -> None:
    """Save a screenshot without machine-specific paths (the demo agent's interpreter)."""
    app.save_screenshot(name, str(OUT))
    path = OUT / name
    svg = path.read_text(encoding="utf-8")
    path.write_text(svg.replace(sys.executable, "python"), encoding="utf-8")


SIZE = (100, 36)
PROJECT_README = "# my-project\n\nA small example project.\n"


async def wait(pilot: object, condition: object, timeout: float = 20) -> None:
    """Let the app run until ``condition()`` holds."""
    assert callable(condition)
    pause = pilot.pause
    async with asyncio.timeout(timeout):
        while not condition():
            await pause(0.05)


async def session_shots(project: Path) -> None:
    """Screens of a demo session."""
    spec = next(s for s in BUILTIN_AGENTS if s.id == "demo")
    app = AcpTui(Settings(theme="tokyo-night", images="halfcell", tabs="always"), project, spec)
    async with app.run_test(size=SIZE) as pilot:
        await wait(pilot, lambda: isinstance(app.screen, SessionScreen) and bool(app.screen.state))
        screen = app.screen
        assert isinstance(screen, SessionScreen)

        async def send(text: str) -> None:
            assert screen.state is not None
            screen.state.stop_reason = None
            screen.prompt.focus()
            screen.prompt.load_text(text)
            screen.prompt.move_cursor(screen.prompt.document.end)
            await pilot.press("enter")

        def done() -> bool:
            return screen.state is not None and screen.state.stop_reason is not None

        await send("Give me the tour of @README.md")
        await wait(pilot, lambda: isinstance(app.screen, PermissionScreen))
        await pilot.pause(0.5)
        app.save_screenshot("permission.svg", str(OUT))
        await pilot.press("1")
        await wait(pilot, done)
        await pilot.pause(1)
        plan = screen.conversation.query_one(PlanView)
        screen.conversation.scroll_to_widget(plan, animate=False, top=True)
        await pilot.pause(0.3)
        app.save_screenshot("session.svg", str(OUT))

        await pilot.press("ctrl+b")  # the sidebar: plan and files; the plan inline in one line
        tree = screen.sidebar.file_tree
        await wait(pilot, lambda: bool(tree.root.children))
        tree.root.children[0].expand()
        await wait(pilot, lambda: bool(tree.root.children[0].children))
        screen.conversation.scroll_to_widget(plan, animate=False, top=True)
        await pilot.pause(0.5)
        app.save_screenshot("sidebar.svg", str(OUT))
        await pilot.press("ctrl+b")

        await send("/subagent")
        await wait(pilot, done)
        await pilot.pause(0.5)
        screen.query_one(SubagentView).focus()
        await pilot.pause(0.3)
        app.save_screenshot("subagent.svg", str(OUT))

        await send("/elicit")
        await wait(pilot, lambda: isinstance(app.screen, FormElicitationScreen))
        await pilot.pause(0.5)
        app.save_screenshot("elicitation.svg", str(OUT))
        await pilot.press("escape")
        await wait(pilot, done)

        await send("/media")
        await wait(pilot, done)
        await pilot.pause(0.5)
        image = screen.query(ImageView).first()
        screen.conversation.scroll_to_widget(image, animate=False, top=True)
        await pilot.pause(0.3)
        app.save_screenshot("images.svg", str(OUT))

        await pilot.press("ctrl+o")
        await wait(pilot, lambda: isinstance(app.screen, ConfigScreen))
        await pilot.pause(0.3)
        app.save_screenshot("options.svg", str(OUT))
        await pilot.press("escape")

        await pilot.press("f3")
        await pilot.pause(0.3)
        app.save_screenshot("settings.svg", str(OUT))
        await pilot.press("escape")

        await pilot.press("ctrl+t")
        app.screen.post_message(AgentPicker.Picked(spec, str(project)))
        await wait(pilot, lambda: len(app.tabs) > 1 and app.screen is not screen)
        other = app.screen
        assert isinstance(other, SessionScreen)
        await wait(pilot, lambda: other.state is not None and other.connected)
        other.prompt.load_text("/slow")
        other.prompt.move_cursor(other.prompt.document.end)
        await pilot.press("enter")
        await pilot.pause(0.6)
        app.save_screenshot("tabs.svg", str(OUT))
        await app.action_quit()


async def picker_shot(project: Path) -> None:
    """The agent picker."""
    app = AcpTui(Settings(theme="tokyo-night"), project)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause(0.5)
        _save(app, "picker.svg")


async def launcher_shot(project: Path) -> None:
    """The agent picker with pinned agents (number keys start them)."""
    settings = Settings(theme="tokyo-night", pinned_agents=["claude", "codex", "agentpool"])
    app = AcpTui(settings, project)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause(0.5)
        _save(app, "launcher.svg")


async def diagram_shot(project: Path) -> None:
    """Mermaid diagrams from the demo agent, drawn as text."""
    spec = next(s for s in BUILTIN_AGENTS if s.id == "demo")
    app = AcpTui(Settings(theme="tokyo-night", diagrams="text"), project, spec)
    async with app.run_test(size=SIZE) as pilot:
        await wait(pilot, lambda: isinstance(app.screen, SessionScreen) and bool(app.screen.state))
        screen = app.screen
        assert isinstance(screen, SessionScreen)
        screen.prompt.load_text("/diagram")
        screen.prompt.move_cursor(screen.prompt.document.end)
        await pilot.press("enter")
        await wait(pilot, lambda: screen.state is not None and screen.state.stop_reason is not None)
        fences = [fence for fence in screen.query(MermaidFence) if fence.mermaid]
        await wait(pilot, lambda: fences and all(fence.shown == "text" for fence in fences))
        message = screen.query(AgentMessageView).last()
        screen.conversation.scroll_to_widget(message, animate=False, top=True)
        await pilot.pause(0.3)
        _save(app, "diagrams.svg")
        await app.action_quit()


def main() -> None:
    """Write the screenshots."""
    os.environ["ACPTUI_DEMO_DELAY"] = "0.001"
    os.environ["ACPTUI_HISTORY"] = os.devnull  # no history written, none shown
    os.environ["ACPTUI_SESSIONS"] = os.devnull
    os.environ["ACPTUI_PROBES"] = os.devnull
    OUT.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp())
    project = root / "my-project"
    project.mkdir()
    (project / "README.md").write_text(PROJECT_README, encoding="utf-8")
    try:
        asyncio.run(session_shots(project))
        asyncio.run(picker_shot(project))
        asyncio.run(launcher_shot(project))
        asyncio.run(diagram_shot(project))
    finally:
        shutil.rmtree(root)


if __name__ == "__main__":
    main()
