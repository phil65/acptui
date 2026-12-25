"""Session tabs: several agents at once, each in its own Textual mode."""

from typing import TYPE_CHECKING

from textual.widgets import Input

from acptui.config import Settings
from acptui.ui.app import AcpTui
from acptui.ui.screens.dialogs import TabsScreen
from acptui.ui.screens.permission import PermissionScreen
from acptui.ui.screens.picker import AgentPicker
from acptui.ui.widgets.tabs import SessionTabs, TabInfo, tab_content
from tests.test_app import SIZE, until


if TYPE_CHECKING:
    from pathlib import Path

    import pytest
    from textual.pilot import Pilot

    from acptui.config import AgentSpec
    from acptui.ui.screens.session import SessionScreen


def test_tab_content_marks_the_active_tab() -> None:
    tab = TabInfo("session-1", "Demo agent: a very long session title indeed", "waiting", True)
    content = tab_content(1, tab)
    assert content.plain.startswith(" 1 ? Demo agent: a very long ses")
    assert content.plain.endswith("… ")


async def ready(pilot: Pilot[None], screen: SessionScreen) -> None:
    await until(pilot, lambda: screen.state is not None and screen.connected)


async def test_tabs_run_sessions_side_by_side(demo_spec: AgentSpec, workdir: Path) -> None:
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        first = app.tabs["session-1"]
        await ready(pilot, first)
        assert not first.query_one(SessionTabs).has_class("-visible")  # one tab: no bar

        await pilot.press("ctrl+t")
        assert isinstance(app.screen, AgentPicker)
        await pilot.press("escape")  # back to the tab
        assert app.screen is first
        await pilot.press("ctrl+t")
        app.screen.post_message(AgentPicker.Picked(demo_spec, str(workdir / "src")))
        await until(pilot, lambda: len(app.tabs) == 2)
        second = app.tabs["session-2"]
        await ready(pilot, second)
        assert app.screen is second
        assert second.cwd == workdir / "src"
        assert first.connection is not second.connection  # an agent per tab
        bar = second.query_one(SessionTabs)
        await until(pilot, lambda: bar.has_class("-visible") and len(bar.tabs) == 2)
        assert [t.active for t in bar.tabs] == [False, True]

        await pilot.press("alt+left")
        assert app.screen is first
        await pilot.press("alt+right")
        assert app.screen is second

        await pilot.press("ctrl+s")
        assert isinstance(app.screen, TabsScreen)
        await pilot.press("up", "enter")
        assert app.screen is first

        await pilot.press("alt+w")
        await until(pilot, lambda: list(app.tabs) == ["session-2"])
        assert app.screen is second
        assert first.closing
        await pilot.press("alt+w")
        await until(pilot, lambda: not app.tabs)
        assert isinstance(app.screen, AgentPicker)


async def test_a_background_tab_waits_with_its_question(
    demo_spec: AgentSpec, workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ACPTUI_DEMO_DELAY", "0.05")  # time to look away before it asks
    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        first = app.tabs["session-1"]
        await ready(pilot, first)
        second = app.open_tab(demo_spec)
        await ready(pilot, second)
        app.switch_tab("session-1")
        first.prompt.load_text("edit the readme")
        first.prompt.focus()
        await pilot.press("end", "enter")
        app.switch_tab("session-2")  # look away before the agent asks
        await until(pilot, lambda: first.waiting)
        await pilot.pause(0.2)
        assert app.screen is second  # the dialog waits for its tab
        assert first.tab_state == "waiting"
        assert app.alerts[-1].kind == "question"
        assert app.alerts[-1].outside  # not shown: notify outside the app
        bar = second.query_one(SessionTabs)
        await until(pilot, lambda: bar.tabs[0].state == "waiting")
        assert " 1 ? Demo agent" in str(bar.render())

        app.switch_tab("session-1")
        await until(pilot, lambda: isinstance(app.screen, PermissionScreen))
        await pilot.press("1")
        await until(
            pilot, lambda: first.state is not None and first.state.stop_reason == "end_turn"
        )


async def test_the_picker_changes_the_directory(demo_spec: AgentSpec, workdir: Path) -> None:
    app = AcpTui(Settings(), workdir)
    async with app.run_test(size=SIZE) as pilot:
        picker = app.screen
        assert isinstance(picker, AgentPicker)
        await pilot.press("d")
        field = app.screen.query_one(Input)
        field.value = "src"
        await pilot.press("enter")
        assert picker.cwd == str((workdir / "src").resolve())
        await pilot.press("d")
        app.screen.query_one(Input).value = "nope"
        await pilot.press("enter")
        assert picker.cwd == str((workdir / "src").resolve())  # not a directory: unchanged


async def test_picker_escape_returns_to_origin_tab_and_dialog_allows_tab_keys(
    demo_spec: AgentSpec, workdir: Path
) -> None:
    """#51: escape in picker goes back to the tab you came from; tab keys work over dialogs."""
    from aclientp.schema.v2 import (
        CommandPermissionSubject,
        PermissionOption,
        RequestPermissionRequest,
    )

    app = AcpTui(Settings(), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        first = app.tabs["session-1"]
        await ready(pilot, first)
        second = app.open_tab(demo_spec)
        await ready(pilot, second)
        third = app.open_tab(demo_spec)
        await ready(pilot, third)
        app.switch_tab("session-1")
        assert app.screen is first

        # ctrl+t from tab 1, then escape -> returns to tab 1 (not tab 3)
        await pilot.press("ctrl+t")
        assert isinstance(app.screen, AgentPicker)
        await pilot.press("escape")
        assert app.screen is first

        # Open a permission dialog on tab 1, then switch to tab 2 with alt+right
        assert first.state is not None
        req = RequestPermissionRequest(
            session_id=first.state.session_id,
            title="Run ls?",
            subject=CommandPermissionSubject(command="ls", cwd=str(workdir)),
            options=[PermissionOption(option_id="y", name="Yes", kind="allow_once")],
        )
        import asyncio

        task = asyncio.create_task(first.request_permission(req))
        await until(pilot, lambda: isinstance(app.screen, PermissionScreen))
        await pilot.press("alt+right")
        await until(pilot, lambda: app.screen is second)
        await pilot.press("alt+left")
        await until(pilot, lambda: isinstance(app.screen, PermissionScreen))
        await pilot.press("1")
        await asyncio.wait_for(task, 5)


async def test_expand_thoughts_setting_updates_open_tab_conversation(
    demo_spec: AgentSpec, workdir: Path
) -> None:
    """#50: changing expand_thoughts in settings updates open tabs' ConversationView."""
    from acptui.ui.screens.settings import SettingsChanged

    app = AcpTui(Settings(expand_thoughts=False), workdir, demo_spec)
    async with app.run_test(size=SIZE) as pilot:
        first = app.tabs["session-1"]
        await ready(pilot, first)
        assert not first.conversation.expand_thoughts
        app.on_settings_changed(SettingsChanged(Settings(expand_thoughts=True), "expand_thoughts"))
        assert first.expand_thoughts is True
        assert first.conversation.expand_thoughts is True


async def test_recent_session_resume_for_remote_and_custom_command(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#44: remote recent session skips local dir check; custom command keeps full command."""
    from acptui.recent import RecentSession

    opened: list[tuple[AgentSpec, object, str | None]] = []

    app = AcpTui(Settings(), workdir)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause(0.1)

        def fake_open_tab(
            spec: AgentSpec,
            cwd: Path | None = None,
            *,
            resume_id: str | None = None,
            setup: object = None,
            focus: bool = True,
        ):
            opened.append((spec, cwd, resume_id))

        monkeypatch.setattr(app, "open_tab", fake_open_tab)

        # 1) Remote session with a directory that does not exist locally
        remote = RecentSession(
            agent_id="wss://agent.example/acp",
            agent_name="remote",
            command=(),
            url="wss://agent.example/acp",
            session_id="rem-1",
            cwd="/srv/only-on-remote",
            title="Remote",
        )
        app.on_agent_picker_resume(AgentPicker.Resume(remote))
        assert len(opened) == 1
        assert opened[0][0].url == "wss://agent.example/acp"
        assert str(opened[0][1]) == "/srv/only-on-remote"
        assert opened[0][2] == "rem-1"

        # 2) Custom command whose basename collides with a registry agent ("goose")
        custom = RecentSession(
            agent_id="goose",
            agent_name="goose",
            command=("/opt/bin/goose", "acp", "--profile", "work"),
            url=None,
            session_id="cust-1",
            cwd=str(workdir),
            title="Custom",
        )
        app.on_agent_picker_resume(AgentPicker.Resume(custom))
        assert len(opened) == 2
        assert opened[1][0].command == ("/opt/bin/goose", "acp", "--profile", "work")


async def test_recent_sessions_keep_the_configured_agent_and_the_options(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A configured agent keeps its headers and environment, also after it was renamed."""
    from acptui.protocol.connection import SessionSetup
    from acptui.recent import RecentSession

    url = "wss://agent.example/acp"
    settings = Settings.model_validate({
        "agents": {
            "corp": {"name": "Corp", "url": url, "headers": {"X-API-Key": "key"}},
            "mine": {"name": "New name", "command": ["/opt/bin/agent"], "env": {"MODE": "x"}},
        }
    })
    opened: list[tuple[AgentSpec, SessionSetup | None]] = []
    setup = SessionSetup(system_prompt="Be brief")  # from the command line

    def open_tab(
        spec: AgentSpec,
        cwd: Path | None = None,
        *,
        resume_id: str | None = None,
        setup: SessionSetup | None = None,
    ) -> None:
        opened.append((spec, setup))

    app = AcpTui(settings, workdir, setup_factory=lambda _: setup)
    async with app.run_test(size=SIZE):
        monkeypatch.setattr(app, "open_tab", open_tab)
        remote = RecentSession("corp", "Corp", (), url, "s-1", "/srv/app")
        app.on_agent_picker_resume(AgentPicker.Resume(remote))
        renamed = RecentSession("mine", "Old name", ("/opt/bin/agent",), None, "s-2", str(workdir))
        app.on_agent_picker_resume(AgentPicker.Resume(renamed))

    assert opened[0][0].headers == {"X-API-Key": "key"}
    assert opened[1][0].env == {"MODE": "x"}
    assert [given for _, given in opened] == [setup, None]  # for the first agent
