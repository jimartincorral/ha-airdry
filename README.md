# AirDry for Home Assistant

**AirDry** is a Home Assistant custom integration that tracks active laundry drying sessions, estimates remaining drying time using psychrometric physics and 48-hour weather forecasts, and gives actionable advice for windows, fans, dehumidifiers, radiators, and air conditioners.

Zero external Python dependencies. Configured entirely from the Home Assistant UI using **Config Subentries** (one hub, unlimited indoor/outdoor drying zones).

---

## Features

- **Multi-load tracking:** start one or multiple independent loads (even inside the **same** zone, e.g., two racks on a terrace), move any load between zones while keeping accumulated progress and delivered effort, and close loads individually.
- **Physics-based estimates:** Magnus-Tetens saturation vapor pressure, **Stull (2011) wet-bulb depression**, temperature-diffusivity adjustment, **vapor pressure deficit (VPD)**, **absolute humidity (g/m³)**, dew point, and a **two-phase drying curve** (constant-rate `0–70%` plus falling-rate `70–100%`).
- **48-hour outdoor simulation:** combines your local outdoor sensors (exponential bias correction with a persistent microclimate floor) with cached hourly `weather.get_forecasts`, tuned wind scaling (`v^0.75`), sun exposure, rain gate, wind gust warnings, and sunset checks. Loads that need longer continue at the average rate of those 48 hours.
- **Smart indoor advice:** compares **indoor vs. outdoor absolute humidity** (not misleading relative humidity) before advising whether to open or close windows, detects window + radiator waste, warns when heating needs ventilation, flags mold risk, and prioritizes equipment by efficiency (dehumidifier, circulation fan, AC `dry` only when `T >= 21 °C` and `RH >= 60%`, or AC `heat` / heating adjustments).
- **Device-linked actions:** one-tap `airdry.apply_recommended_action` triggers your linked AC, radiator, fan, dehumidifier, or manual boost switch.
- **Censoring-safe auto-calibration (v1.1):** per-zone manual speed factor (`0.5–2.0`, default `1.0`) combined with optional finish-time feedback (`just_right`, `already_dry`, `still_damp`). Checking late (`already_dry`) **never** slows the model down. Loads that did more than 20% of their drying in another zone do not change the factor.
- **Decoupled channels:** ships with optional **Mobile App** and **Telegram** automation blueprints.
- **Localized:** English (`en`) and Spanish (`es`).

---

## Installation (HACS / Home Assistant Marketplace)

1. Open **HACS / Marketplace** in Home Assistant.
2. Add custom repository: `https://github.com/jimartincorral/ha-airdry` (category: **Integration**).
3. Install **AirDry** and restart Home Assistant.
4. Go to **Settings → Devices & Services → Add Integration → AirDry**.

### Manual installation

Copy `custom_components/airdry/` into your Home Assistant `<config>/custom_components/airdry/` directory and restart Home Assistant.

---

## Configuration

### 1. Hub setup

- **Primary weather entity** (required): any `weather.*` entity supporting hourly forecasts.
- **Fallback weather entity** (optional).
- **Outdoor temperature & humidity sensors** (optional): override the weather entity for outdoor absolute humidity calculations.
- **Central heating schedule or binary sensor** (optional): prevents AirDry from suggesting raising radiators outside heating hours.

To change these later, open the hub's menu and select **Reconfigure**. Zones and active loads are kept.

Readings may use any unit Home Assistant supports. AirDry converts them, and reports its own values in °C, km/h, and hours.

If a zone has no temperature or humidity from any source, its estimates and advice become unavailable and its loads pause until readings return. During a weather outage, outdoor zones keep using the last forecast for up to 6 hours.

### 2. Drying zones (Config Subentries)

After creating the hub, click **Add drying zone** to add any number of zones:

- **Indoor room:** requires temperature & humidity sensors; optionally links window/door sensors, AC (`climate`), radiators (`climate`), fans (`fan`), dehumidifier (`humidifier`), or a manual boost switch (if you have a non-integrated AC/fan).
- **Outdoor (open air) / Outdoor (covered):** optional local T/RH sensors, wind exposure (`exposed`, `partial`, `sheltered`), and sun exposure (`full_sun`, `partial_sun`, `shade`).

---

## Entities

### Hub device

| Entity | Description |
|---|---|
| `sensor.<hub>_best_drying_zone` | Fastest safe zone right now, with full zone comparison in attributes. |
| `sensor.<hub>_active_sessions` | Count of currently active drying sessions. |

### Per-zone device

| Entity | Type | Description |
|---|---|---|
| `sensor.<zone>_status` | `enum` | `idle`, `drying`, `dry`, `rain_alert` (also for dry loads still outside with rain within 6 hours) |
| `sensor.<zone>_drying_time_estimate` | `duration` (`h`) | Always-live estimate for a fresh normal load (`168` at most). |
| `sensor.<zone>_time_remaining` | `duration` (`h`) | Remaining time for the active session (`unavailable` when idle). |
| `sensor.<zone>_estimated_ready` | `timestamp` | Estimated finish timestamp while drying (`unavailable` if the load would need more than a week). |
| `sensor.<zone>_drying_progress` | `%` | Accumulated drying progress (`0–100%`). |
| `sensor.<zone>_primary_advice` | `enum` | Prioritized advice code with full `advice_items`, `actionable_suggestions`, VPD, absolute humidity, rain forecast, and wind gusts in attributes. |
| `binary_sensor.<zone>_drying_active` | `running` | `on` while a session is active. |
| `binary_sensor.<zone>_rain_risk` | `problem` | Outdoor zones only. |
| `binary_sensor.<zone>_mold_risk` | `moisture` | Indoor zones only. |
| `select.<zone>_load_type` | `select` | Type of the next load: `light`, `normal`, `heavy`, `delicate`. Loads already drying keep theirs; use `airdry.update_load` to correct one. |
| `button.<zone>_start_drying` | `button` | Start a session using the selected load type. |
| `button.<zone>_mark_dry` | `button` | Close the active session. |
| `switch.<zone>_manual_boost` | `switch` | Created only if non-integrated AC/fan option is enabled. |
| `sensor.<zone>_vpd` | Diagnostic | Disabled by default (`kPa`). |
| `sensor.<zone>_absolute_humidity` | Diagnostic | Disabled by default (`g/m³`). |

---

## Actions (Services) & Events

### Actions

- `airdry.start_drying` — start a new load (`zone`, optional `load_type`, `initial_progress`, `label`, `replace_existing`). Supports optional response. Replaced loads fire `airdry_session_finished` with `replaced: true`.
- `airdry.move_drying` — move a load (`to_zone`, plus `session_id` or `from_zone`) keeping progress, delivered units, and start time.
- `airdry.finish_drying` — close a load (`session_id` or `zone`, optional censoring-safe `feedback`: `none` / `just_right` / `already_dry` / `still_damp`) and return elapsed time, final progress, and calibration result.
- `airdry.update_load` — correct a load's `load_type` or `label` (`session_id`, or `zone` if it has only one load). Its progress is recalculated for the new type.
- `airdry.evaluate` — refresh forecasts/sensors and return detailed JSON metrics, active `sessions`, and advice for one or all zones (`SupportsResponse.ONLY`). With several hubs, it covers all of them unless you set `entry_id`; each zone and session has its hub's `entry_id`.
- `airdry.apply_recommended_action` — run a suggested climate action (`zone`, optional `action_type`).
- `airdry.reset_calibration` — reset a zone's learned auto-calibration factor back to `1.0`.

### Events

- `airdry_session_started`
- `airdry_estimated_dry`
- `airdry_rain_alert` — rain now or within 2 hours; can repeat for a load after an hour without that risk
- `airdry_advice_changed`
- `airdry_session_finished`

---

## Companion Blueprints

Import from `blueprints/automation/airdry/` (or via GitHub URL once published):

- **Mobile App Drying Flow:** `blueprints/automation/airdry/mobile_app_drying_flow.yaml`. Asks where you hung the laundry when the washer finishes, and how dry it was when you collect it. Create one automation per phone. Any phone can answer, and the question then disappears from the others.
- **Telegram Interactive Drying Flow:** `blueprints/automation/airdry/telegram_drying_flow.yaml`. Requires Home Assistant 2026.3 or later. Offers all your AirDry zones automatically, and can optionally ask where you hung the laundry when the washer finishes. Create an `input_text` helper to have the active status message update itself.

To get blueprint changes, re-import the blueprint in **Settings → Automations & scenes → Blueprints**. Your automations keep their settings.

---

## Roadmap

- **v1.1:** Multiple concurrent loads per zone, per-load move time alternatives (`move_alternatives`), continuous forecast interpolation with startup sensor guard, persistent microclimate bias correction, forecast caching, and censoring-safe auto-calibration from finish feedback (`just_right`, `already_dry`, `still_damp`).
- **v1.2:** Optimal move-time crossover recommendations (`best_move_timing`, `best_move_at`, `best_move_saving_hours`) for active loads across zones, with rain safety guard.
- **v1.3:** What-if fan/AC/boost drying previews (`estimate_normal_boost_hours`, `time_remaining_boost_hours`) and weekly heating-schedule-aware indoor projections (`schedule.get_schedule`).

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
