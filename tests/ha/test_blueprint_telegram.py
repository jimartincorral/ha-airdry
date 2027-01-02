"""Run the Telegram blueprint as a real automation."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from awesomeversion import AwesomeVersion
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import __version__
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from .common import (
    FakeWeather,
    advance,
    advance_until_dry,
    set_room,
    settle,
    setup_blueprint,
    setup_hub,
    zone,
)

pytestmark = pytest.mark.skipif(
    AwesomeVersion(__version__) < "2026.3.0",
    reason="telegram_bot.send_message has no chat_id before Home Assistant 2026.3",
)

HOME_CHAT = 111
OTHER_CHAT = -222
TRACKER = "input_text.airdry_message"
WASHER = "sensor.washer"


class Telegram:
    """A Telegram bot whose messages can be read and tapped."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        # Message ID -> chat, text, and buttons
        self.messages: dict[int, dict[str, Any]] = {}
        self.last_id = 0
        self.answers: list[tuple[str, bool]] = []
        register = hass.services.async_register
        register(
            "telegram_bot",
            "send_message",
            self._async_send,
            supports_response=SupportsResponse.OPTIONAL,
        )
        register("telegram_bot", "edit_message", self._async_edit)
        register("telegram_bot", "answer_callback_query", self._async_answer)

    async def _async_send(self, call: ServiceCall) -> ServiceResponse:
        message_id = len(self.messages) + 1
        self._show(message_id, call.data)
        return {"chats": [{"chat_id": call.data["chat_id"], "message_id": message_id}]}

    async def _async_edit(self, call: ServiceCall) -> None:
        assert self.messages[call.data["message_id"]]["chat"] == call.data["chat_id"]
        self._show(call.data["message_id"], call.data)

    async def _async_answer(self, call: ServiceCall) -> None:
        self.answers.append((call.data["message"], call.data["show_alert"]))

    def _show(self, message_id: int, data: dict[str, Any]) -> None:
        buttons: dict[str, str] = {}
        assert isinstance(data["inline_keyboard"], list)
        for row in data["inline_keyboard"]:
            assert row
            for title, command in row:
                assert len(command.encode()) <= 64, "Telegram's limit for button data"
                buttons[title] = command
        assert 0 < len(data["message"]) <= 4096
        assert "None" not in data["message"]
        self.last_id = message_id
        self.messages[message_id] = {
            "chat": data["chat_id"],
            "text": data["message"],
            "buttons": buttons,
        }

    @property
    def text(self) -> str:
        """Return the text of the last message sent or edited."""
        return self.messages[self.last_id]["text"]

    @property
    def buttons(self) -> list[str]:
        """Return the button titles of the last message sent or edited."""
        return list(self.messages[self.last_id]["buttons"])

    async def write(self, command: str, chat: int = HOME_CHAT) -> None:
        """Send a command to the bot."""
        self.hass.bus.async_fire("telegram_command", {"command": command, "chat_id": chat})
        await settle(self.hass)

    async def tap(self, title: str, message_id: int | None = None) -> None:
        """Tap a button, by default of the last message."""
        message_id = message_id or self.last_id
        await self.send_callback(self.messages[message_id]["buttons"][title], message_id)

    async def send_callback(self, data: str, message_id: int) -> None:
        """Send the event of a tapped button."""
        chat = self.messages[message_id]["chat"]
        self.hass.bus.async_fire(
            "telegram_callback",
            {
                "id": "4382900211776430185",
                "data": data,
                "message": {"message_id": message_id, "chat": {"id": chat}},
            },
        )
        await settle(self.hass)


@pytest.fixture
async def telegram(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory
) -> AsyncGenerator[Telegram]:
    """Provide a Telegram bot, a washer, and a message tracker."""
    # Live updates run every quarter of an hour, so start at a known minute
    freezer.move_to("2026-06-01T10:02:00+00:00")
    hass.states.async_set(WASHER, "running")
    await async_setup_component(
        hass, "input_text", {"input_text": {"airdry_message": {"max": 100}}}
    )
    yield Telegram(hass)
    # Stops the timer of the live update trigger
    await hass.services.async_call("automation", "turn_off", {"entity_id": "all"}, blocking=True)


async def _setup(hass: HomeAssistant, tmp_path: Path, **inputs: Any) -> None:
    await setup_blueprint(
        hass,
        tmp_path,
        "telegram_drying_flow.yaml",
        {"telegram_chat_id": float(HOME_CHAT), "live_message_tracker": TRACKER, **inputs},
    )


def _tracker(hass: HomeAssistant) -> str:
    return hass.states.get(TRACKER).state


async def test_manage_loads_in_three_zones(
    hass: HomeAssistant, telegram: Telegram, freezer: FrozenDateTimeFactory, tmp_path: Path
) -> None:
    entry = await setup_hub(
        hass,
        zone("Terrace", "outdoor"),
        zone("Laundry", "indoor", **set_room(hass)),
        zone("Kid's \"attic\"", "indoor", **set_room(hass, "attic")),
    )
    # Automations made with the previous blueprint still have these inputs
    await _setup(hass, tmp_path, zone_1="Terrace", zone_2="Laundry")
    zones = ["Terrace", "Laundry", "Kid's \"attic\""]

    await telegram.write("/tender@my_bot", OTHER_CHAT)
    assert "Where did you hang the laundry?" in telegram.text
    assert telegram.buttons == zones
    assert telegram.messages[1]["chat"] == OTHER_CHAT

    await telegram.tap(zones[2])
    assert telegram.buttons == ["Light", "Normal", "Heavy", "⬅️ Back"]
    await telegram.tap("Heavy")
    # How big it is matters in indoor zones
    assert telegram.buttons == ["Small (2 kg)", "Medium (4 kg)", "Large (6 kg)", "⬅️ Back"]
    await telegram.tap("⬅️ Back")
    await telegram.tap("Heavy")
    await telegram.tap("Large (6 kg)")
    (load,) = entry.runtime_data.data.sessions
    assert (load.zone_name, load.load_type, load.load_size) == (zones[2], "heavy", "large")
    assert telegram.answers[-1] == (f"Load started in {zones[2]}", False)
    assert f"#1 {zones[2]} (heavy, large)" in telegram.text
    assert _tracker(hass).startswith(f"{OTHER_CHAT}:1:live:")

    # With several other zones, moving asks which one
    await telegram.tap("↪️ Move #1")
    assert telegram.buttons == ["Terrace", "Laundry", "⬅️ Back"]
    assert _tracker(hass).startswith(f"{OTHER_CHAT}:1:menu:")
    await telegram.tap("Laundry")
    assert entry.runtime_data.data.sessions[0].zone_name == "Laundry"
    assert telegram.answers[-1] == ("Moved to Laundry", False)
    assert _tracker(hass).startswith(f"{OTHER_CHAT}:1:live:")

    freezer.tick(timedelta(minutes=1))
    await telegram.tap("➕ Add load")
    assert telegram.buttons == [*zones, "⬅️ Back"]
    await telegram.tap("Terrace")
    await telegram.tap("Normal")
    assert "2 active load(s)" in telegram.text

    await telegram.tap("✅ Dry #1")
    await telegram.tap("✅ Just right")
    assert "Load collected from Laundry" in telegram.text
    assert telegram.buttons == ["🔄 View active loads"]
    await telegram.tap("🔄 View active loads")
    await telegram.tap("✅ Dry #1")
    await telegram.tap("⏰ Already dry")
    assert entry.runtime_data.data.sessions == []
    assert telegram.buttons == []
    assert _tracker(hass) == ""
    assert len(telegram.messages) == 1


async def test_damp_load_stays_open(
    hass: HomeAssistant, telegram: Telegram, freezer: FrozenDateTimeFactory, tmp_path: Path
) -> None:
    entry = await setup_hub(hass, zone("Terrace", "outdoor"), zone("Patio", "outdoor"))
    await _setup(hass, tmp_path)
    await entry.runtime_data.async_start_drying("Terrace")
    await advance_until_dry(hass, freezer, entry, "Terrace")
    await telegram.write("/tender")
    assert "Ready to check!" in telegram.text

    await telegram.tap("✅ Dry #1")
    assert "If it's still damp, the load stays open" in telegram.text
    damp = telegram.messages[1]["buttons"]["💧 Still damp"]
    await telegram.tap("💧 Still damp")
    (load,) = entry.runtime_data.data.sessions
    assert telegram.answers[-1] == (f"Kept open, ~{load.time_remaining_hours}h left", False)
    assert f"Remaining: ~{load.time_remaining_hours}h" in telegram.text
    assert _tracker(hass).startswith(f"{HOME_CHAT}:1:live:")

    # Someone else closes it before the answer
    await entry.runtime_data.async_finish_drying("Terrace")
    await telegram.send_callback(damp, 1)
    assert telegram.answers[-1] == ("Already closed", False)
    assert "already closed" in telegram.text


async def test_move_directly_with_two_zones(
    hass: HomeAssistant, telegram: Telegram, tmp_path: Path
) -> None:
    entry = await setup_hub(
        hass, zone("Terrace", "outdoor"), zone("Laundry", "indoor", **set_room(hass))
    )
    await _setup(hass, tmp_path)
    await entry.runtime_data.async_start_drying("Terrace")

    await telegram.write("/tender")
    await telegram.tap("↪️ Move #1")
    assert entry.runtime_data.data.sessions[0].zone_name == "Laundry"


async def test_failures_are_reported(
    hass: HomeAssistant,
    telegram: Telegram,
    freezer: FrozenDateTimeFactory,
    tmp_path: Path,
) -> None:
    hass.states.async_set("fan.laundry", "off")
    entry = await setup_hub(
        hass,
        zone("Terrace", "outdoor"),
        zone("Laundry", "indoor", **set_room(hass), fan_entities=["fan.laundry"]),
    )
    await _setup(hass, tmp_path)
    await entry.runtime_data.async_start_drying("Laundry")
    await telegram.write("/tender")

    # The fan is already on by the time the button is tapped
    hass.states.async_set("fan.laundry", "on")
    await advance(hass, freezer, entry, 10)
    await settle(hass)
    await telegram.tap("⚡ Apply: fan on")
    answer, is_popup = telegram.answers[-1]
    assert "Couldn't apply" in answer
    assert is_popup

    # The load is closed from somewhere else
    await entry.runtime_data.async_finish_drying("Laundry")
    await telegram.tap("↪️ Move #1")
    answer, is_popup = telegram.answers[-1]
    assert "Couldn't move" in answer
    assert is_popup
    assert "No active loads" in telegram.text


async def test_buttons_of_older_messages(
    hass: HomeAssistant, telegram: Telegram, tmp_path: Path
) -> None:
    entry = await setup_hub(hass, zone("Terrace", "outdoor"), zone("Patio", "outdoor"))
    await _setup(hass, tmp_path)
    await telegram.write("/tender")

    for data in ("/airdry_pick_z1", "/airdry_ask_gone", "/airdry_cancel", "/airdry_"):
        await telegram.send_callback(data, 1)
        assert telegram.answers[-1] == ("That button is out of date", False)
        assert telegram.buttons == ["Terrace", "Patio"]
    await telegram.send_callback("/airdry_start_z1_normal", 1)
    assert "Couldn't start" in telegram.answers[-1][0]
    assert entry.runtime_data.data.sessions == []

    # Other bots' buttons are not ours to answer
    answered = len(telegram.answers)
    for data in ("/lights_on", "123", "/airdryer_on"):
        await telegram.send_callback(data, 1)
    assert len(telegram.answers) == answered


async def test_washer_prompt(hass: HomeAssistant, telegram: Telegram, tmp_path: Path) -> None:
    entry = await setup_hub(hass, zone("Terrace", "outdoor"), zone("Patio", "outdoor"))
    await _setup(hass, tmp_path, washer_entity=WASHER)

    for state in ("finished", "unavailable", "finished"):
        hass.states.async_set(WASHER, state)
        await settle(hass)
    assert len(telegram.messages) == 1
    assert telegram.messages[1]["chat"] == HOME_CHAT
    assert "Laundry finished!" in telegram.text

    await telegram.tap("Patio")
    await telegram.tap("Light")
    assert entry.runtime_data.data.sessions[0].zone_name == "Patio"


async def test_alerts_and_live_updates(
    hass: HomeAssistant,
    telegram: Telegram,
    freezer: FrozenDateTimeFactory,
    tmp_path: Path,
) -> None:
    entry = await setup_hub(hass, zone("Terrace", "outdoor"), zone("Patio", "outdoor"))
    await _setup(hass, tmp_path, enable_dry_alert=True, enable_rain_alert=True)
    await entry.runtime_data.async_start_drying("Terrace")
    await telegram.write("/tender")
    before = telegram.text

    # The status message updates itself every 15 minutes
    now = dt_util.utcnow()
    freezer.move_to(now + timedelta(minutes=30 - now.minute % 15, seconds=-now.second))
    async_fire_time_changed(hass)
    await settle(hass)
    assert telegram.last_id == 1
    assert telegram.text != before

    await advance_until_dry(hass, freezer, entry, "Terrace")
    await settle(hass)
    alert_id = 2
    assert telegram.messages[alert_id]["text"] == "✅ Estimated drying complete in Terrace."
    assert "Ready to check!" in telegram.messages[1]["text"]

    # Closing the load from the alert leaves the live message to update itself
    await telegram.tap("✅ Mark dry", alert_id)
    await telegram.tap("✅ Just right", alert_id)
    assert _tracker(hass).startswith(f"{HOME_CHAT}:1:live:")
    now = dt_util.utcnow()
    freezer.move_to(now + timedelta(minutes=30 - now.minute % 15, seconds=-now.second))
    async_fire_time_changed(hass)
    await settle(hass)
    assert telegram.messages[1]["text"] == "✅ All laundry loads have been collected."
    assert _tracker(hass) == ""


async def test_dry_alert_from_own_refresh(
    hass: HomeAssistant,
    telegram: Telegram,
    freezer: FrozenDateTimeFactory,
    tmp_path: Path,
) -> None:
    entry = await setup_hub(hass, zone("Terrace", "outdoor"), zone("Patio", "outdoor"))
    await _setup(hass, tmp_path, enable_dry_alert=True)
    await entry.runtime_data.async_start_drying("Terrace", initial_progress=99.9)

    # The refresh that finds the load dry is the automation's own
    freezer.tick(timedelta(minutes=5))
    await telegram.write("/tender")
    assert [m["text"] for m in telegram.messages.values()][1:] == [
        "✅ Estimated drying complete in Terrace."
    ]


async def test_zones_without_data(
    hass: HomeAssistant,
    telegram: Telegram,
    weather: FakeWeather,
    freezer: FrozenDateTimeFactory,
    tmp_path: Path,
) -> None:
    weather.forecast_available = False
    weather.set_state("unavailable")
    entry = await setup_hub(
        hass, zone("Terrace", "outdoor"), zone("Laundry", "indoor", **set_room(hass))
    )
    await advance(hass, freezer, entry, 10)
    await settle(hass)
    await _setup(hass, tmp_path)

    await telegram.write("/tender")
    assert "• Terrace: no data" in telegram.text
    assert "20.0 °C, 55.0%" in telegram.text
    await telegram.tap("Terrace")
    await telegram.tap("Normal")
    assert "Waiting for sensor or weather data" in telegram.text


async def test_load_size_question_turned_off(
    hass: HomeAssistant, telegram: Telegram, tmp_path: Path
) -> None:
    entry = await setup_hub(hass, zone("Laundry", "indoor", **set_room(hass)))
    await _setup(hass, tmp_path, ask_load_size=False)
    await telegram.write("/tender")
    await telegram.tap("Laundry")
    await telegram.tap("Normal")
    (load,) = entry.runtime_data.data.sessions
    assert load.load_size == "medium"
    assert "#1 Laundry (normal)" in telegram.text


async def test_new_alerts(hass: HomeAssistant, telegram: Telegram, tmp_path: Path) -> None:
    entry = await setup_hub(hass, zone("Laundry", "indoor", **set_room(hass)))
    await _setup(hass, tmp_path, enable_hang_alert=True, enable_seems_dry_alert=True)
    session = (await entry.runtime_data.async_start_drying("Laundry"))["session"]
    await telegram.write("/tender")
    tracked = _tracker(hass)

    hass.bus.async_fire(
        "airdry_good_time_to_hang",
        {
            "zone_name": "Laundry",
            "drying_hours": 5.5,
            "estimated_ready": (dt_util.utcnow() + timedelta(hours=5.5)).isoformat(),
        },
    )
    await settle(hass)
    # 3:02 at the test home
    assert telegram.text == "🧺 Good time to hang laundry in Laundry: dry in ~5.5h (08:32)."
    # Alerts are messages of their own, and leave the status message alone
    assert telegram.last_id == 2
    assert _tracker(hass) == tracked
    await telegram.tap("➕ Add load")
    assert "pick zone" in telegram.text

    hass.bus.async_fire(
        "airdry_seems_dry", {"session_id": session["session_id"], "zone_name": "Laundry"}
    )
    await settle(hass)
    assert telegram.last_id == 3
    assert telegram.text == "👕 Laundry seems dry in Laundry: it no longer makes the room humid."
    await telegram.tap("✅ Mark dry")
    await telegram.tap("✅ Just right")
    assert entry.runtime_data.data.sessions == []
