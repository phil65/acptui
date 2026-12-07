from aclientp.schema.v2 import (
    BooleanSessionConfigOption,
    SelectSessionConfigOption,
    SessionConfigSelectOption,
)

from acptui.ui.screens.dialogs import faster_label, speed_option


def _select(current: str) -> SelectSessionConfigOption:
    return SelectSessionConfigOption(
        config_id="speed",
        name="Speed",
        category="speed",
        current_value=current,
        options=[
            SessionConfigSelectOption(value="standard", name="Standard"),
            SessionConfigSelectOption(value="fast", name="Fast"),
            SessionConfigSelectOption(value="turbo", name="Turbo"),
        ],
    )


def test_a_boolean_speed_option_is_faster_when_true() -> None:
    option = BooleanSessionConfigOption(
        config_id="fast", name="Fast mode", category="speed", current_value=True
    )
    assert faster_label(option) == "Fast mode"
    assert faster_label(option.model_copy(update={"current_value": False})) is None


def test_a_select_speed_option_is_slowest_first() -> None:
    assert faster_label(_select("standard")) is None
    assert faster_label(_select("turbo")) == "Turbo"


def test_the_first_speed_option_wins() -> None:
    other = BooleanSessionConfigOption(config_id="x", name="X", current_value=True)
    first, second = _select("fast"), _select("turbo")
    assert speed_option([other, first, second]) is first
    assert speed_option([other]) is None
