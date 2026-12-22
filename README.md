# AirDry for Home Assistant

**AirDry** is a Home Assistant custom integration that tracks active laundry drying sessions, estimates remaining drying time using psychrometric physics and 48-hour weather forecasts, and gives actionable advice for windows, fans, dehumidifiers, radiators, and air conditioners.

Zero external Python dependencies. Configured entirely from the Home Assistant UI using **Config Subentries** (one hub, unlimited indoor/outdoor drying zones).

---

## Features

- **Real drying session tracking:** start a load in any zone, run multiple loads simultaneously, move a load between zones while keeping accumulated progress, and close it with elapsed-time summary.
- **Physics-based estimates:** Magnus-Tetens saturation vapor pressure, **Stull (2011) wet-bulb depression**, **vapor pressure deficit (VPD)**, **absolute humidity (g/m³)**, dew point, and a **two-phase drying curve** (constant-rate `0–70%` plus falling-rate `70–100%`).
- **48-hour outdoor simulation:** combines your local outdoor sensors (bias-corrected for the first 4 hours) with hourly `weather.get_forecasts`, sublinear wind scaling (`v^0.6`), sun exposure, rain gate, wind gust warnings, and sunset checks.
- **Smart indoor advice:** compares **indoor vs. outdoor absolute humidity** (not misleading relative humidity) before advising whether to open or close windows, detects window + radiator waste, warns when heating needs ventilation, flags mold risk, and prioritizes equipment by efficiency (dehumidifier, circulation fan, AC `dry` only when `T >= 21 °C` and `RH >= 60%`, or AC `heat` / heating adjustments).
- **Device-linked actions:** one-tap `airdry.apply_recommended_action` triggers your linked AC, radiator, fan, dehumidifier, or manual boost switch.
- **Manual calibration (v1.0):** per-zone speed factor (`0.5–2.0`, default `1.0`) to tune estimates to your rack density, spin speed, or microclimate.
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
| `sensor.<zone>_status` | `enum` | `idle`, `drying`, `dry`, `rain_alert` |
| `sensor.<zone>_drying_time_estimate` | `duration` (`h`) | Always-live estimate for a fresh normal load. |
| `sensor.<zone>_time_remaining` | `duration` (`h`) | Remaining time for the active session (`unavailable` when idle). |
| `sensor.<zone>_estimated_ready` | `timestamp` | Estimated finish timestamp while drying. |
| `sensor.<zone>_drying_progress` | `%` | Accumulated drying progress (`0–100%`). |
| `sensor.<zone>_primary_advice` | `enum` | Prioritized advice code with full `advice_items`, `actionable_suggestions`, VPD, absolute humidity, rain forecast, and wind gusts in attributes. |
| `binary_sensor.<zone>_drying_active` | `running` | `on` while a session is active. |
| `binary_sensor.<zone>_rain_risk` | `problem` | Outdoor zones only. |
| `binary_sensor.<zone>_mold_risk` | `moisture` | Indoor zones only. |
| `select.<zone>_load_type` | `select` | `light`, `normal`, `heavy`, `delicate`. |
| `button.<zone>_start_drying` | `button` | Start a session using the selected load type. |
| `button.<zone>_mark_dry` | `button` | Close the active session. |
| `switch.<zone>_manual_boost` | `switch` | Created only if non-integrated AC/fan option is enabled. |
| `sensor.<zone>_vpd` | Diagnostic | Disabled by default (`kPa`). |
| `sensor.<zone>_absolute_humidity` | Diagnostic | Disabled by default (`g/m³`). |

---

## Actions (Services) & Events

### Actions

- `airdry.start_drying` — start/restart a session (`zone`, optional `load_type`, `initial_progress`). Supports optional response.
- `airdry.move_drying` — move a session (`from_zone`, `to_zone`) keeping progress and start time.
- `airdry.finish_drying` — close a session (`zone`) and return elapsed time & final progress.
- `airdry.evaluate` — refresh and return detailed JSON metrics/advice for one or all zones (`SupportsResponse.ONLY`).
- `airdry.apply_recommended_action` — run a suggested climate action (`zone`, optional `action_type`).

### Events

- `airdry_session_started`
- `airdry_estimated_dry`
- `airdry_rain_alert`
- `airdry_advice_changed`
- `airdry_session_finished`

---

## Companion Blueprints

Import from `blueprints/automation/airdry/` (or via GitHub URL once published):

- **Mobile App Drying Flow:** `blueprints/automation/airdry/mobile_app_drying_flow.yaml`
- **Telegram Interactive Drying Flow:** `blueprints/automation/airdry/telegram_drying_flow.yaml`

---

## Roadmap

- **v1.1:** Optional automatic per-zone calibration based on user feedback when closing sessions (`just_right`, `still_damp`, `already_very_dry`).
- **v1.2:** Optional spin-speed factor (`800–1600 RPM`) and washer integration presets.

---

## Development

```bash
python3 -m unittest discover -s tests -t . -v
```

Licensed under the [MIT License](LICENSE).
