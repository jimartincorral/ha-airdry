"""Run the Mobile App blueprint as real automations."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from .common import (
    FakeWeather,
    advance,
    advance_until_dry,
    set_room,
    settle,
    setup_blueprint,
    setup_hub,
    zone,
    zone_device,
)

WASHER = "sensor.washer"


class Phone:
    """A phone that receives notifications and taps their buttons."""

    def __init__(self, hass: HomeAssistant, name: str) -> None:
        self.hass = hass
        self.action = f"notify.{name}"
        self.received: list[dict[str, Any]] = []
        self.cleared: list[str] = []
        hass.services.async_register("notify", name, self._async_notify)

    async def _async_notify(self, call: ServiceCall) -> None:
        if call.data["message"] == "clear_notification":
            self.cleared.append(call.data["data"]["tag"])
        else:
            self.received.append(dict(call.data))

    @property
    def buttons(self) -> dict[str, str]:
        """Return the buttons of the latest notification."""
        actions = self.received[-1].get("data", {}).get("actions", [])
        return {button["title"]: button["action"] for button in actions}

    async def tap(self, title: str) -> None:
        """Tap a button of the latest notification."""
        self.hass.bus.async_fire(
            "mobile_app_notification_action", {"action": self.buttons[title]}
        )
        await settle(self.hass)


async def _setup(hass: HomeAssistant, tmp_path: Path, *phones: Phone, **inputs: Any) -> None:
    hass.states.async_set(WASHER, "running")
    base = {"washer_entity": WASHER, "zone_1": "Terrace", "zone_2": "Laundry", **inputs}
    base = {name: value for name, value in base.items() if value is not None}
    await setup_blueprint(
        hass,
        tmp_path,
        "mobile_app_drying_flow.yaml",
        *({**base, "notify_action": phone.action} for phone in phones),
    )


async def _set_washer(hass: HomeAssistant, *states: str) -> None:
    for state in states:
        hass.states.async_set(WASHER, state)
        await settle(hass)


async def _hub(hass: HomeAssistant, **room: Any) -> MockConfigEntry:
    return await setup_hub(
        hass, zone("Terrace", "outdoor"), zone("Laundry", "indoor", **set_room(hass), **room)
    )


async def test_one_tap_starts_one_load_with_two_phones(
    hass: HomeAssistant, weather: FakeWeather, tmp_path: Path
) -> None:
    entry = await _hub(hass)
    first, second = Phone(hass, "first"), Phone(hass, "second")
    await _setup(hass, tmp_path, first, second)

    await _set_washer(hass, "finished")
    assert list(first.buttons) == list(second.buttons) == ["Terrace", "Laundry"]

    await first.tap("Laundry")

    (load,) = entry.runtime_data.data.sessions
    assert load.zone_name == "Laundry"
    assert first.received[-1]["title"] == "AirDry: Laundry"
    assert f"~{load.time_remaining_hours}h" in first.received[-1]["message"]
    # The other phone gets no reply, and its question goes away
    assert len(second.received) == 1
    assert first.cleared == second.cleared == ["airdry_prompt"]


async def test_zones_chosen_from_the_list(
    hass: HomeAssistant, weather: FakeWeather, tmp_path: Path
) -> None:
    entry = await _hub(hass)
    phone = Phone(hass, "phone")
    # The third zone was deleted from AirDry later
    await _setup(
        hass,
        tmp_path,
        phone,
        zone_1=zone_device(hass, entry, "Terrace"),
        zone_2=zone_device(hass, entry, "Laundry"),
        zone_3="0123456789abcdef0123456789abcdef",
    )

    await _set_washer(hass, "finished")
    assert list(phone.buttons) == ["Terrace", "Laundry"]
    await phone.tap("Laundry")
    assert entry.runtime_data.data.sessions[0].zone_name == "Laundry"
    assert phone.received[-1]["title"] == "AirDry: Laundry"


async def test_one_zone_is_enough(
    hass: HomeAssistant, weather: FakeWeather, tmp_path: Path
) -> None:
    entry = await setup_hub(hass, zone("Terrace", "outdoor"))
    phone = Phone(hass, "phone")
    await _setup(hass, tmp_path, phone, zone_2=None)

    await _set_washer(hass, "finished")
    assert list(phone.buttons) == ["Terrace"]
    await phone.tap("Terrace")
    assert len(entry.runtime_data.data.sessions) == 1


async def test_zone_chosen_twice(
    hass: HomeAssistant, weather: FakeWeather, tmp_path: Path
) -> None:
    await _hub(hass)
    phone = Phone(hass, "phone")
    await _setup(hass, tmp_path, phone, zone_3="Terrace")
    await _set_washer(hass, "finished")
    actions = phone.received[-1]["data"]["actions"]
    assert [button["title"] for button in actions] == ["Terrace", "Laundry"]


async def test_washer_reconnecting_does_not_ask_again(
    hass: HomeAssistant, weather: FakeWeather, tmp_path: Path
) -> None:
    await _hub(hass)
    phone = Phone(hass, "phone")
    await _setup(hass, tmp_path, phone)

    await _set_washer(hass, "finished")
    assert len(phone.received) == 1
    await _set_washer(hass, "unavailable", "finished", "unknown", "finished")
    assert len(phone.received) == 1
    await _set_washer(hass, "running", "finished")
    assert len(phone.received) == 2


async def test_feedback_calibrates_and_clears_notifications(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory, tmp_path: Path
) -> None:
    entry = await _hub(hass)
    first, second = Phone(hass, "first"), Phone(hass, "second")
    await _setup(hass, tmp_path, first, second)
    await _set_washer(hass, "finished")
    await first.tap("Terrace")
    load_id = entry.runtime_data.data.sessions[0].session_id

    await advance_until_dry(hass, freezer, entry, "Terrace")
    await settle(hass)
    assert first.received[-1]["title"] == "✅ Laundry likely dry (Terrace)"
    assert second.received[-1] | {"data": None} == first.received[-1] | {"data": None}

    await second.tap("✅ Mark dry")
    assert len(entry.runtime_data.data.sessions) == 1
    assert list(second.buttons) == ["✅ Just right", "⏰ Already dry", "💧 Still damp"]
    assert first.received[-1]["title"] == "✅ Laundry likely dry (Terrace)"

    await second.tap("✅ Just right")
    assert entry.runtime_data.data.sessions == []
    assert "Load closed after" in second.received[-1]["message"]
    assert "Calibration: 1.0 →" in second.received[-1]["message"]
    assert first.cleared[-1] == second.cleared[-1] == f"airdry_{load_id}"

    # The first phone acts on its old notification
    await first.tap("✅ Mark dry")
    await first.tap("✅ Just right")
    assert first.received[-1]["message"] == "That load was already closed."


async def test_damp_load_stays_open(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory, tmp_path: Path
) -> None:
    entry = await _hub(hass)
    phone = Phone(hass, "phone")
    await _setup(hass, tmp_path, phone)
    await _set_washer(hass, "finished")
    await phone.tap("Terrace")
    await advance_until_dry(hass, freezer, entry, "Terrace")
    await settle(hass)
    await phone.tap("✅ Mark dry")
    assert "still damp, the load stays open" in phone.received[-1]["message"]

    await phone.tap("💧 Still damp")
    (load,) = entry.runtime_data.data.sessions
    assert load.progress_pct < 100
    assert phone.received[-1]["title"] == "AirDry: Terrace still drying"
    message = phone.received[-1]["message"]
    assert message.startswith(f"Load kept open, ~{load.time_remaining_hours}h left. Calibration: 1.0 →")
    assert phone.received[-1]["data"]["tag"] == f"airdry_{load.session_id}"
    assert list(phone.buttons) == ["✅ Mark dry"]

    # It's announced again, and the answer closes it
    await advance_until_dry(hass, freezer, entry, "Terrace")
    await settle(hass)
    assert phone.received[-1]["title"] == "✅ Laundry likely dry (Terrace)"
    await phone.tap("✅ Mark dry")
    answers = phone.buttons
    await phone.tap("✅ Just right")
    assert entry.runtime_data.data.sessions == []

    # Someone else closed it before the answer
    hass.bus.async_fire("mobile_app_notification_action", {"action": answers["💧 Still damp"]})
    await settle(hass)
    assert phone.received[-1]["message"] == "That load was already closed."


async def test_damp_load_without_estimate(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory, tmp_path: Path
) -> None:
    weather.forecast_available = False
    weather.set_state("unavailable")
    entry = await _hub(hass)
    await advance(hass, freezer, entry, 10)
    phone = Phone(hass, "phone")
    await _setup(hass, tmp_path, phone)
    await _set_washer(hass, "finished")
    await phone.tap("Terrace")
    await phone.tap("✅ Mark dry")
    await phone.tap("💧 Still damp")
    assert phone.received[-1]["message"] == "Load kept open."
    assert len(entry.runtime_data.data.sessions) == 1


async def test_failures_are_reported(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory, tmp_path: Path
) -> None:
    hass.states.async_set("fan.laundry", "off")
    entry = await _hub(hass, fan_entities=["fan.laundry"])
    phone = Phone(hass, "phone")
    await _setup(hass, tmp_path, phone, zone_1="Balcony")

    await _set_washer(hass, "finished")
    await phone.tap("Balcony")
    assert phone.received[-1]["title"] == "⚠️ Load not started"
    assert "Balcony" in phone.received[-1]["message"]

    await _set_washer(hass, "running", "finished")
    await phone.tap("Laundry")
    await phone.tap("Medium (4 kg)")
    # Someone turns the fan on first, so the tip no longer applies
    hass.states.async_set("fan.laundry", "on")
    await advance(hass, freezer, entry, 10)
    await settle(hass)
    # The button names what it does, which isn't always the tip in the message
    await phone.tap("⚡ Apply: fan on")
    assert phone.received[-1]["title"] == "⚠️ Tip not applied"
    assert "fan on" in phone.received[-1]["message"]


async def test_zones_without_data(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory, tmp_path: Path
) -> None:
    weather.forecast_available = False
    weather.set_state("unavailable")
    entry = await _hub(hass)
    await advance(hass, freezer, entry, 10)
    await settle(hass)
    phone = Phone(hass, "phone")
    await _setup(hass, tmp_path, phone)

    await _set_washer(hass, "finished")
    assert phone.received[-1]["message"].startswith("Terrace: no data · Laundry: ~")
    await phone.tap("Terrace")
    assert phone.received[-1]["message"] == "Load started. Waiting for sensor or weather data."


async def test_rain_alert(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory, tmp_path: Path
) -> None:
    entry = await _hub(hass)
    phone = Phone(hass, "phone")
    await _setup(hass, tmp_path, phone)
    await entry.runtime_data.async_start_drying("Terrace")
    weather.set_state("rainy")
    await advance(hass, freezer, entry, 10)
    await settle(hass)

    assert phone.received[-1]["title"] == "🌧️ Rain alert: Terrace"
    assert list(phone.buttons) == ["✅ Mark dry"]


async def test_load_size(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory, tmp_path: Path
) -> None:
    """The load is tracked even if nobody says how big it is."""
    entry = await _hub(hass)
    phone = Phone(hass, "phone")
    await _setup(hass, tmp_path, phone)
    await _set_washer(hass, "finished")
    await phone.tap("Laundry")
    (medium,) = entry.runtime_data.data.sessions
    assert medium.load_size == "medium"
    message = phone.received[-1]["message"]
    assert message.startswith(f"Estimated ~{medium.time_remaining_hours}h for a medium load · Tip")
    assert message.endswith("How much laundry is it?")
    sizes = phone.buttons
    assert list(sizes) == ["Small (2 kg)", "Medium (4 kg)", "Large (6 kg)"]

    await phone.tap("Large (6 kg)")
    (large,) = entry.runtime_data.data.sessions
    assert (large.session_id, large.load_size) == (medium.session_id, "large")
    assert large.time_remaining_hours > medium.time_remaining_hours
    assert phone.received[-1]["data"]["tag"] == f"airdry_{large.session_id}"
    message = phone.received[-1]["message"]
    assert message.startswith(f"Estimated ~{large.time_remaining_hours}h for a large load · Tip")
    assert "?" not in message
    assert list(phone.buttons) == ["✅ Mark dry"]

    await entry.runtime_data.async_finish_drying("Laundry")
    hass.bus.async_fire("mobile_app_notification_action", {"action": sizes["Small (2 kg)"]})
    await settle(hass)
    assert phone.received[-1]["message"] == "That load was already closed."


async def test_load_size_is_not_always_asked(
    hass: HomeAssistant, weather: FakeWeather, tmp_path: Path
) -> None:
    await _hub(hass)
    phone, other = Phone(hass, "phone"), Phone(hass, "other")
    await _setup(hass, tmp_path, phone)
    await _set_washer(hass, "finished")
    # It changes nothing outdoors
    await phone.tap("Terrace")
    assert list(phone.buttons) == ["✅ Mark dry"]
    assert " load" not in phone.received[-1]["message"]
    assert other.received == []


async def test_load_size_question_turned_off(
    hass: HomeAssistant, weather: FakeWeather, tmp_path: Path
) -> None:
    await _hub(hass)
    phone = Phone(hass, "phone")
    await _setup(hass, tmp_path, phone, ask_load_size=False)
    await _set_washer(hass, "finished")
    await phone.tap("Laundry")
    assert list(phone.buttons) == ["✅ Mark dry"]
    assert "for a medium load" in phone.received[-1]["message"]


GOOD_TIME = {"zone_id": "x", "zone_name": "Terrace", "drying_hours": 5.2}
SEEMS_DRY = {"session_id": "abc", "zone_name": "Laundry"}


async def test_new_alerts_are_off_at_first(
    hass: HomeAssistant, weather: FakeWeather, tmp_path: Path
) -> None:
    await _hub(hass)
    phone = Phone(hass, "phone")
    await _setup(hass, tmp_path, phone)
    ready = dt_util.utcnow() + timedelta(hours=5.2)
    hass.bus.async_fire(
        "airdry_good_time_to_hang", {**GOOD_TIME, "estimated_ready": ready.isoformat()}
    )
    hass.bus.async_fire("airdry_seems_dry", SEEMS_DRY)
    await settle(hass)
    assert phone.received == []


async def test_good_time_alert(
    hass: HomeAssistant, weather: FakeWeather, freezer: FrozenDateTimeFactory, tmp_path: Path
) -> None:
    await _hub(hass)
    phone = Phone(hass, "phone")
    await _setup(hass, tmp_path, phone, enable_hang_alert=True)
    freezer.move_to("2026-01-15 20:00:00+00:00")  # 12:00 at the test home

    async def _message(hours: float) -> str:
        ready = dt_util.utcnow() + timedelta(hours=hours)
        hass.bus.async_fire(
            "airdry_good_time_to_hang",
            {**GOOD_TIME, "drying_hours": hours, "estimated_ready": ready.isoformat()},
        )
        await settle(hass)
        assert phone.received[-1]["title"] == "🧺 Good time to hang laundry"
        return phone.received[-1]["message"]

    assert await _message(5.5) == "Terrace: dry in ~5.5h (17:30)."
    assert await _message(20.0) == "Terrace: dry in ~20.0h (08:00 tomorrow)."
    assert await _message(40.0) == "Terrace: dry in ~40.0h."


async def test_seems_dry_alert(
    hass: HomeAssistant, weather: FakeWeather, tmp_path: Path
) -> None:
    entry = await _hub(hass)
    phone = Phone(hass, "phone")
    await _setup(hass, tmp_path, phone, enable_seems_dry_alert=True)
    session = (await entry.runtime_data.async_start_drying("Laundry"))["session"]
    hass.bus.async_fire("airdry_seems_dry", {**SEEMS_DRY, "session_id": session["session_id"]})
    await settle(hass)
    assert phone.received[-1]["title"] == "👕 Laundry seems dry (Laundry)"
    await phone.tap("✅ Mark dry")
    await phone.tap("✅ Just right")
    assert entry.runtime_data.data.sessions == []
