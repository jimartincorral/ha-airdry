# AirDry for Home Assistant

**AirDry** is a Home Assistant custom integration that tracks active laundry drying sessions, estimates remaining drying time using psychrometric physics and 48-hour weather forecasts, and gives actionable advice for windows, fans, dehumidifiers, radiators, and air conditioners.

Zero external Python dependencies. Configured entirely from the Home Assistant UI using **Config Subentries** (one hub, unlimited indoor/outdoor drying zones).

![Dashboard with a load drying on the terrace and another in the laundry room: time remaining, progress, risks, and advice](https://raw.githubusercontent.com/jimartincorral/ha-airdry/main/docs/images/dashboard.png)

[Installation](#installation) · [Configuration](#configuration) · [Entities](#entities) · [Actions and events](#actions-and-events) · [Blueprints](#blueprints) · [Troubleshooting](#troubleshooting)

---

## Features

- **Multi-load tracking:** start one or multiple independent loads (even inside the **same** zone, e.g., two racks on a terrace), move any load between zones while keeping accumulated progress and delivered effort, and close loads individually.
- **Physics-based estimates:** Magnus-Tetens saturation vapor pressure, **Stull (2011) wet-bulb depression**, temperature-diffusivity adjustment, **vapor pressure deficit (VPD)**, **absolute humidity (g/m³)**, dew point, and a **two-phase drying curve** (constant-rate `0–70%` plus falling-rate `70–100%`).
- **Room humidity:** laundry makes its room more humid, which slows it down. Indoor estimates count this for all loads in the room, based on its size, open windows, and devices that remove water.
- **48-hour outdoor simulation:** combines your local outdoor sensors (exponential bias correction with a persistent microclimate floor) with cached hourly `weather.get_forecasts`, tuned wind scaling (`v^0.75`), the sun's heat by its height and the clouds, sun exposure, rain that makes loads wetter, wind gust warnings, and sunset checks. Loads that need longer continue at the average rate of those 48 hours.
- **Smart indoor advice:** compares **indoor vs. outdoor absolute humidity** (not misleading relative humidity) before advising whether to open or close windows, detects window + radiator waste, warns when heating needs ventilation, flags mold risk, and prioritizes equipment by efficiency (dehumidifier, circulation fan, AC `dry` only when `T >= 21 °C` and `RH >= 60%`, or AC `heat` / heating adjustments).
- **Device-linked actions:** one-tap `airdry.apply_recommended_action` triggers your linked AC, radiator, fan, dehumidifier, or manual boost switch.
- **Censoring-safe auto-calibration:** per-zone manual speed factor (`0.5–2.0`, default `1.0`) combined with optional finish-time feedback (`just_right`, `already_dry`, `still_damp`). Checking late **never** slows the model down: only loads that were `still_damp` when they should have been dry do, by how much longer they took. Loads that did more than 20% of their drying in another zone do not change the factor.
- **Decoupled channels:** ships with optional **Mobile App** and **Telegram** automation blueprints.
- **When to hang the next load:** suggests the best time and zone within the next 48 hours, from the forecast and the loads that are still drying.
- **Load history:** remembers the estimated and actual drying times of the last 100 loads, and shows how accurate each zone's estimates are.
- **Notices dry laundry (experimental):** tells from the humidity of a room that the laundry in it is dry, without relying on the estimate.
- **Spin speed and load size:** counts how much water the washing machine left in the laundry, and how much of it ends up in the room.
- **When to move a load:** estimates how long each load would take in every other zone, and the best time to move it.
- **Repair notices:** tells you when an entity it uses is missing, or when your weather provider has no hourly forecast.
- **Localized:** English (`en`) and Spanish (`es`).

---

## Installation

Requires Home Assistant 2025.6 or later.

[![Open AirDry in the Marketplace or HACS on your Home Assistant](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=jimartincorral&repository=ha-airdry&category=integration)

1. Select the button above and download **AirDry**. If the button doesn't work, open **Settings > Marketplace** (**HACS** before Home Assistant 2026.11), add `https://github.com/jimartincorral/ha-airdry` as a custom repository of type **Integration**, and download it there.
2. Restart Home Assistant.
3. Select the button below, or go to **Settings > Devices & services > Add integration** and choose **AirDry**.

[![Add the AirDry integration to your Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=airdry)

**Manual installation:** copy `custom_components/airdry/` into `<config>/custom_components/airdry/` and restart Home Assistant.

**To remove AirDry:** go to **Settings > Devices & services > AirDry**, open the hub's menu, and select **Delete**. This also deletes its loads, history, and calibration. Then remove AirDry from the Marketplace or HACS, and restart Home Assistant.

---

## Configuration

### 1. Hub setup

- **Primary weather entity** (required): choose one with hourly forecasts. A forecast every 3 hours, as in OpenWeatherMap's free plan, works too. Without them, AirDry assumes that the current weather won't change and can't warn you about coming rain.
- **Fallback weather entity** (optional).
- **Outdoor temperature & humidity sensors** (optional): override the weather entity for outdoor absolute humidity calculations.
- **Central heating schedule or binary sensor** (optional): prevents AirDry from suggesting raising radiators outside heating hours.

To change these later, open the hub's menu and select **Reconfigure**. Zones and active loads are kept.

Readings may use any unit Home Assistant supports. AirDry converts them, and reports its own values in °C, km/h, and hours.

If a zone has no temperature or humidity from any source, its estimates and advice become unavailable and its loads pause until readings return. During a weather outage, outdoor zones keep using the last forecast for up to 6 hours.

### 2. Drying zones (Config Subentries)

After creating the hub, click **Add drying zone** to add any number of zones:

- **Indoor room:** requires temperature & humidity sensors; set the room's size (12 m² by default), because laundry dries slower in a small room; optionally links window/door sensors, AC (`climate`), radiators (`climate`), fans (`fan`), dehumidifier (`humidifier`), or a manual boost switch (if you have a non-integrated AC/fan).
- **Outdoor (open air) / Outdoor (covered):** optional local T/RH sensors, wind exposure (`exposed`, `partial`, `sheltered`), and sun exposure (`full_sun`, `partial_sun`, `shade`).

### 3. Options

The hub's **Configure** button has these options:

| Option | Default |
|---|---|
| Default load type | Normal |
| Default spin speed | 1200 rpm |
| Update interval | 10 minutes |
| Rain probability threshold | 60% |
| Strong wind gust alert threshold | 35 km/h |
| Indoor mold risk humidity threshold | 70% |
| Automatic calibration from finish feedback | On |

Set the **default spin speed** to what your washing machine usually does. Laundry spun at 800 rpm has about a third more water than at 1200 rpm, and takes that much longer to dry. For a load that was spun differently, use the `spin_speed` of `airdry.start_drying`.

---

## Entities

Entity IDs depend on your zone names, areas, and language, so this list uses the names you see in Home Assistant.

### Hub

| Entity | Description |
|---|---|
| **Best drying zone** (sensor) | Fastest safe zone right now, with a comparison of all zones in the attributes. |
| **Active sessions** (sensor) | Number of loads that are drying. |
| **Best time to hang** (sensor) | When to hang the next load for it to dry fast. If that's now, since when. The attributes have the zone, the drying time then and now, and the best time in each zone. |
| **Good time to hang** (binary sensor) | On while waiting wouldn't save much drying time. |

AirDry only suggests waiting if it saves at least an hour of drying, plus 12 minutes for each hour you wait. It never suggests waiting for a time at night, one with rain on the laundry, or one so late that the load wouldn't be dry when the forecast ends.

### Each zone

<img src="https://raw.githubusercontent.com/jimartincorral/ha-airdry/main/docs/images/zone.png" alt="Device page of an indoor zone with its controls and sensors" width="376">

If a zone has several loads, these entities show the slowest one, and their attributes list all of them.

| Entity | Description |
|---|---|
| **Status** (sensor) | `idle`, `drying`, `dry`, or `rain_alert` (also for dry loads still outside with rain within 6 hours). |
| **Drying time estimate** (sensor) | Hours a new normal, medium load at the default spin speed would take next to the loads that hang there already, always up to date (`168` at most). |
| **Time remaining** (sensor) | Hours left for the active load. Unavailable without one. |
| **Estimated ready** (sensor) | When the active load should be dry. Unavailable if that would take more than a week. |
| **Drying progress** (sensor) | Progress of the active load, `0–100%`. |
| **Primary advice** (sensor) | The most important advice. The attributes have all advice, suggested actions, rain forecast, and wind gusts. |
| **Drying active** (binary sensor) | On while a load is drying. |
| **Rain risk** (binary sensor) | Outdoor zones only. |
| **Mold risk** (binary sensor) | Indoor zones only. |
| **Laundry seems dry** (binary sensor) | Indoor zones only, [experimental](#laundry-that-seems-dry). On once the laundry no longer makes the room humid. Unknown if the humidity doesn't tell. |
| **Load type** (select) | Type of the next load: `light`, `normal`, `heavy`, or `delicate`. Loads already drying keep theirs; use `airdry.update_load` to correct one. |
| **Load size** (select) | Size of the next load by its dry weight: `small` (2 kg), `medium` (4 kg), or `large` (6 kg). It only matters indoors, where a big load makes the room more humid. |
| **Start drying** (button) | Starts a load of the selected type. |
| **Mark dry** (button) | Closes the active load because it's dry, and AirDry learns from how long that took. With several, the one with the most progress. |
| **Still damp** (button) | Press it if a load is still damp when it should be dry. The load stays open with a corrected estimate, and AirDry learns that the zone dries slower. With several, it's for the one with the most progress. |
| **Manual AC / fan boost** (switch) | Only if the zone has an AC or fan that isn't in Home Assistant. Turn it on while you use it. |
| **Estimate accuracy** (sensor) | How close the first estimates for the last 10 loads were to the time those loads took, in %. The attributes tell how many were too short or too long, and by how much on average. |
| **Vapor pressure deficit** (sensor) | In kPa. Disabled by default. |
| **Absolute humidity** (sensor) | In g/m³. Disabled by default. |

To take down a load that isn't dry yet, for example to put it in a dryer, use `airdry.finish_drying` without `feedback` instead of **Mark dry**. Otherwise AirDry learns that the zone dries faster than it does.

Nobody sees the moment a load gets dry, so **Estimate accuracy** only counts loads you gave feedback on, also with **Mark dry**, and is unknown until then. An estimate is right if the load was dry when you checked it after that time. It's too short if the load was still damp by then, and too long if it was dry before. Loads that you moved don't count.

### Laundry that seems dry

Wet laundry makes its room more humid. **Laundry seems dry** turns on once that has almost stopped for 3 hours, taking changes in the weather into account. It doesn't depend on AirDry's estimate, so it also works when that is wrong.

This is experimental. In simulated rooms, it noticed about 60% of the loads, usually 4 to 5 hours after they were dry, and about 1 in 25 of them while they were still a bit damp. It's only a hint: it doesn't close loads or change estimates. To see how well it works in your home, compare `seemed_dry_after_hours` in `airdry.get_history` with when you found the load damp or dry.

It can't tell, and stays unknown:

- until laundry has added 1 g/m³ of water to the air for 3 hours, about 6% of humidity at 20 °C. Small loads, and big or airy rooms, may never get there.
- while a window is open, a dehumidifier or manual boost is on, or an AC is cooling or drying, and for 3 hours after that.
- without the temperature and humidity outdoors.
- after you say that a load that seemed dry is still damp.

Start the load when you hang it. If you do it later, the room is already humid, and the laundry can seem dry too early.

### Dashboard

The dashboard at the top of this page only uses Home Assistant's own cards. This is the section for one zone. Replace the entity IDs with yours:

```yaml
type: grid
cards:
  - type: heading
    heading: Terrace
    icon: mdi:weather-sunny
  - type: tile
    entity: sensor.terrace_status
    name: Status
  - type: tile
    entity: sensor.terrace_time_remaining
    name: Time remaining
  - type: tile
    entity: sensor.terrace_drying_progress
    name: Progress
    features:
      - type: bar-gauge
    grid_options:
      columns: full
  - type: tile
    entity: sensor.terrace_estimated_ready
    name: Ready
  - type: tile
    entity: binary_sensor.terrace_rain_risk
    name: Rain risk
  - type: tile
    entity: sensor.terrace_primary_advice
    name: Advice
    grid_options:
      columns: full
  - type: tile
    entity: button.terrace_start_drying
    name: Start drying
    hide_state: true
    grid_options:
      columns: full
  - type: tile
    entity: button.terrace_mark_dry
    name: Mark dry
    hide_state: true
  - type: tile
    entity: button.terrace_still_damp
    name: Still damp
    hide_state: true
```

---

## Actions and events

### Actions

In the interface you pick zones from a list. In YAML, `zone`, `from_zone`, and `to_zone` also accept the zone's name:

```yaml
action: airdry.start_drying
data:
  zone: Terrace
  load_type: heavy
  label: Towels
```

- `airdry.start_drying` — start a new load (`zone`, optional `load_type`, `load_size`, `spin_speed`, `initial_progress`, `label`, `replace_existing`). Supports optional response. Replaced loads fire `airdry_session_finished` with `replaced: true`.
- `airdry.move_drying` — move a load (`to_zone`, plus `session_id` or `from_zone`) keeping progress, delivered units, and start time.
- `airdry.finish_drying` — close a load (`session_id` or `zone`, optional censoring-safe `feedback`: `none` / `just_right` / `already_dry` / `still_damp`) and return elapsed time, final progress, and calibration result.
- `airdry.keep_drying` — say that a load is still damp when it should be dry (`session_id` or `zone`). It stays open with a corrected estimate, and AirDry learns that the zone dries slower. Returns the zone, the load, and the calibration result.
- `airdry.update_load` — correct a load's `load_type`, `load_size`, `spin_speed`, or `label` (`session_id`, or `zone` if it has only one load). Its progress is recalculated.
- `airdry.get_history` — return the last 100 finished loads, newest first, and the accuracy of each zone (optional `zone`, `SupportsResponse.ONLY`). Each load has its `estimated_hours` and `elapsed_hours`, when it should have been dry (`estimated_dry_after_hours`), when you last found it damp (`found_damp_hours`), when it first [seemed dry](#laundry-that-seems-dry) (`seemed_dry_after_hours`), your `feedback`, and the `estimate_error_hours`, which are negative if the estimate was too short.
- `airdry.evaluate` — refresh forecasts/sensors and return detailed JSON metrics, active `sessions`, the best time to hang the next load (`best_start`), and advice for one or all zones (`SupportsResponse.ONLY`). With several hubs, it covers all of them unless you set `entry_id`; each zone and session has its hub's `entry_id`.
- `airdry.apply_recommended_action` — run a suggested climate action (`zone`, optional `action_type`).
- `airdry.reset_calibration` — reset a zone's learned auto-calibration factor back to `1.0`.

### Events

| Event | When | Extra data |
|---|---|---|
| `airdry_session_started` | A load starts | `load_type`, `load_size`, `spin_speed`, `estimated_hours`, `primary_advice` |
| `airdry_estimated_dry` | A load reaches 100%. Can repeat if rain or `airdry.keep_drying` set it back. | |
| `airdry_seems_dry` | A load [seems dry](#laundry-that-seems-dry) by the humidity of its room | `load_type` |
| `airdry_rain_alert` | It's raining on a load, or will within 2 hours. Can repeat after an hour without that risk. | `raining_now`, `rain_expected_at`, `rain_probability` |
| `airdry_advice_changed` | The primary advice for a load changes | `previous_advice`, `primary_advice` |
| `airdry_session_finished` | A load is closed or replaced | `load_type`, `load_size`, `spin_speed`, `estimated_hours`, `elapsed_hours`, `final_progress_pct`, `calibration`, `replaced` |
| `airdry_good_time_to_hang` | It's a good time to hang laundry, after waiting was better for at least an hour. Good times at night are announced at 7:00. | `drying_hours`, `estimated_ready` |

All of them include `entry_id`, `zone_id`, and `zone_name`. Those about a load also include its `session_id` and `label`.

### Example: know when to do the laundry

The blueprints can do this too.

```yaml
triggers:
  - trigger: event
    event_type: airdry_good_time_to_hang
actions:
  - action: notify.mobile_app_phone
    data:
      message: >
        Good time to hang laundry in {{ trigger.event.data.zone_name }}:
        dry in {{ trigger.event.data.drying_hours }} hours.
```

---

## Blueprints

Both can also ask how big loads in indoor zones are, and tell you when it's a good time to hang laundry or when laundry [seems dry](#laundry-that-seems-dry). The question is on and these two alerts are off by default. You can change that in the automation.

### Mobile app

Asks where you hung the laundry when the washer finishes, and how dry it was when you check it. If it's still damp, the load stays open and you're told again when it should be dry. Create one automation per phone. Any phone can answer, and the question then disappears from the others.

[![Import the mobile app blueprint into your Home Assistant](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fjimartincorral%2Fha-airdry%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fairdry%2Fmobile_app_drying_flow.yaml)

### Telegram

Requires Home Assistant 2026.3 or later. Offers all your AirDry zones automatically, and can optionally ask where you hung the laundry when the washer finishes. Create an `input_text` helper to have the active status message update itself.

[![Import the Telegram blueprint into your Home Assistant](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fjimartincorral%2Fha-airdry%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fairdry%2Ftelegram_drying_flow.yaml)

### Updating

To get blueprint changes, update AirDry first, because new blueprints can need new actions. Then re-import the blueprint in **Settings > Automations & scenes > Blueprints**. Your automations keep their settings.

---

## Troubleshooting

- **An outdoor zone is unavailable:** neither your weather provider nor a sensor reports the temperature or humidity. Reconfigure the hub and add outdoor sensors.
- **AirDry never warns about rain:** check **Settings > Repairs**. If your weather provider has no hourly forecast, choose another one or add a fallback.
- **An entity is missing:** a sensor or device that AirDry uses was deleted, renamed, or disabled. Enable it again, or reconfigure the hub or zone that uses it.
- **Estimates are too long or too short:** check the default spin speed in the hub's options, and the size of indoor rooms in the zone's settings. Then say how dry each load is when you check it, with **Mark dry** and **Still damp** or a blueprint. AirDry adapts to each zone. **Estimate accuracy** and `airdry.get_history` show how it goes. You can also set the zone's speed factor yourself, or start over with `airdry.reset_calibration`.
- **The phone doesn't ask where you hung the laundry:** the blueprint's **Finished state** has to match your washer sensor's state exactly. Check it in the state tool. Also check the name of the notify action.
- **A blueprint's buttons or alerts do nothing:** the blueprint is newer than AirDry. Update AirDry to 1.8.0 or later.
- **The blueprint shows "Unknown device":** the automation still works with the zone's name. Pick the zone from the list to remove the warning.
- **A sensor's history lacks its attributes:** the long lists of loads and zones aren't recorded, to keep your database small.

To report a problem, [open an issue](https://github.com/jimartincorral/ha-airdry/issues) and attach the diagnostics from the hub's menu (**Download diagnostics**).

---

## Development

Requires Python 3.13 or newer.

```bash
pip install -r requirements_test.txt
ruff check .
pytest
```

`tests/` holds fast unit tests for the physics and advice modules. `tests/ha/` runs the integration inside a real Home Assistant instance.

Licensed under the [MIT License](LICENSE).
