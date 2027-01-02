"""Constants for the AirDry integration (no Home Assistant imports)."""

from __future__ import annotations

DOMAIN = "airdry"
SUBENTRY_TYPE_ZONE = "zone"
STORAGE_VERSION = 1

MANUFACTURER = "AirDry"
MODEL_HUB = "Drying Hub"
MODEL_ZONE = "Drying Zone"

# Zone types
ZONE_TYPE_INDOOR = "indoor"
ZONE_TYPE_OUTDOOR = "outdoor"
ZONE_TYPE_OUTDOOR_COVERED = "outdoor_covered"
ZONE_TYPES: tuple[str, ...] = (
    ZONE_TYPE_INDOOR,
    ZONE_TYPE_OUTDOOR,
    ZONE_TYPE_OUTDOOR_COVERED,
)
OUTDOOR_ZONE_TYPES: frozenset[str] = frozenset(
    {ZONE_TYPE_OUTDOOR, ZONE_TYPE_OUTDOOR_COVERED}
)

# Load types and drying duration multipliers (relative to normal = 1.0)
LOAD_LIGHT = "light"
LOAD_NORMAL = "normal"
LOAD_HEAVY = "heavy"
LOAD_DELICATE = "delicate"
LOAD_TYPES: tuple[str, ...] = (
    LOAD_LIGHT,
    LOAD_NORMAL,
    LOAD_HEAVY,
    LOAD_DELICATE,
)
LOAD_FACTORS: dict[str, float] = {
    LOAD_LIGHT: 0.65,
    LOAD_NORMAL: 1.00,
    LOAD_HEAVY: 1.55,
    LOAD_DELICATE: 0.80,
}

# Load sizes, and the water in them relative to a medium load, which is about 4 kg of dry
# laundry. A bigger load takes as long to dry, if its pieces hang apart, but makes the room
# more humid.
LOAD_SIZE_SMALL = "small"
LOAD_SIZE_MEDIUM = "medium"
LOAD_SIZE_LARGE = "large"
LOAD_SIZES: tuple[str, ...] = (LOAD_SIZE_SMALL, LOAD_SIZE_MEDIUM, LOAD_SIZE_LARGE)
LOAD_SIZE_FACTORS: dict[str, float] = {
    LOAD_SIZE_SMALL: 0.5,
    LOAD_SIZE_MEDIUM: 1.0,
    LOAD_SIZE_LARGE: 1.5,
}

# Water left in cotton after spinning, in % of its dry weight, by revolutions per minute
WATER_AFTER_SPIN_PCT: tuple[tuple[int, float], ...] = (
    (400, 100.0),
    (800, 70.0),
    (1200, 52.0),
    (1400, 50.0),
    (1600, 44.0),
)
MIN_SPIN_SPEED = 400
MAX_SPIN_SPEED = 1800
DEFAULT_SPIN_SPEED = 1200  # What the model's drying times are for

# Outdoor exposure factors
WIND_EXPOSED = "exposed"
WIND_PARTIAL = "partial"
WIND_SHELTERED = "sheltered"
WIND_EXPOSURE_OPTIONS: tuple[str, ...] = (
    WIND_EXPOSED,
    WIND_PARTIAL,
    WIND_SHELTERED,
)
WIND_EXPOSURE_FACTORS: dict[str, float] = {
    WIND_EXPOSED: 1.00,
    WIND_PARTIAL: 0.72,
    WIND_SHELTERED: 0.45,
}

SUN_FULL = "full_sun"
SUN_PARTIAL = "partial_sun"
SUN_SHADE = "shade"
SUN_EXPOSURE_OPTIONS: tuple[str, ...] = (
    SUN_FULL,
    SUN_PARTIAL,
    SUN_SHADE,
)
SUN_EXPOSURE_FACTORS: dict[str, float] = {
    SUN_FULL: 1.00,
    SUN_PARTIAL: 0.55,
    SUN_SHADE: 0.15,
}

# Zone status enum values
STATUS_IDLE = "idle"
STATUS_DRYING = "drying"
STATUS_DRY = "dry"
STATUS_RAIN_ALERT = "rain_alert"
ZONE_STATUSES: tuple[str, ...] = (
    STATUS_IDLE,
    STATUS_DRYING,
    STATUS_DRY,
    STATUS_RAIN_ALERT,
)

# Weather conditions treated as active precipitation
RAIN_CONDITIONS: frozenset[str] = frozenset(
    {
        "rainy",
        "pouring",
        "lightning-rainy",
        "hail",
        "snowy",
        "snowy-rainy",
    }
)

# Share of the sun's heat that reaches the laundry in each weather condition, for
# weather providers that don't report the cloud coverage
CONDITION_SUN_FACTORS: dict[str, float] = {
    "sunny": 1.00,
    "clear-night": 1.00,
    "partlycloudy": 0.85,
    "windy": 0.85,
    "cloudy": 0.35,
    "windy-variant": 0.35,
    "fog": 0.25,
    "lightning": 0.20,
    **dict.fromkeys(RAIN_CONDITIONS, 0.20),
}
DEFAULT_SUN_FACTOR = 0.50

# Structured advice codes (translated via translations/*.json)
ADVICE_OPTIMAL_CONDITIONS = "optimal_conditions"
ADVICE_GOOD_CONDITIONS = "good_conditions"
ADVICE_SLOW_CONDITIONS = "slow_conditions"
ADVICE_OPEN_WINDOW = "open_window"
ADVICE_VENTILATE_BRIEFLY = "ventilate_briefly"
ADVICE_CLOSE_WINDOW_HUMID = "close_window_humid"
ADVICE_CLOSE_WINDOW_COLD = "close_window_cold"
ADVICE_CLOSE_WINDOW_RAIN = "close_window_rain"
ADVICE_WINDOW_OPEN_GOOD = "window_open_good"
ADVICE_TURN_OFF_HEATING_WINDOW = "turn_off_heating_window"
ADVICE_TURN_ON_DEHUMIDIFIER = "turn_on_dehumidifier"
ADVICE_TURN_ON_AC_DRY = "turn_on_ac_dry"
ADVICE_TURN_ON_AC_HEAT = "turn_on_ac_heat"
ADVICE_TURN_ON_FAN = "turn_on_fan"
ADVICE_RAISE_HEATING = "raise_heating"
ADVICE_HEATING_OFF_SCHEDULE = "heating_off_schedule"
ADVICE_HEATING_NEEDS_VENTILATION = "heating_needs_ventilation"
ADVICE_MOLD_RISK_HIGH = "mold_risk_high"
ADVICE_FASTER_OUTDOORS = "faster_outdoors"
ADVICE_BRING_INSIDE_RAIN_NOW = "bring_inside_rain_now"
ADVICE_BRING_INSIDE_RAIN_SOON = "bring_inside_rain_soon"
ADVICE_AVOID_RAIN = "avoid_rain"
ADVICE_COVERED_RAIN_SLOW = "covered_rain_slow"
ADVICE_SECURE_CLOTHES_WIND = "secure_clothes_wind"
ADVICE_BRING_INSIDE_SUNSET = "bring_inside_sunset"
ADVICE_COLD_SLOW_DRYING = "cold_slow_drying"

ALL_ADVICE_CODES: tuple[str, ...] = (
    ADVICE_OPTIMAL_CONDITIONS,
    ADVICE_GOOD_CONDITIONS,
    ADVICE_SLOW_CONDITIONS,
    ADVICE_OPEN_WINDOW,
    ADVICE_VENTILATE_BRIEFLY,
    ADVICE_CLOSE_WINDOW_HUMID,
    ADVICE_CLOSE_WINDOW_COLD,
    ADVICE_CLOSE_WINDOW_RAIN,
    ADVICE_WINDOW_OPEN_GOOD,
    ADVICE_TURN_OFF_HEATING_WINDOW,
    ADVICE_TURN_ON_DEHUMIDIFIER,
    ADVICE_TURN_ON_AC_DRY,
    ADVICE_TURN_ON_AC_HEAT,
    ADVICE_TURN_ON_FAN,
    ADVICE_RAISE_HEATING,
    ADVICE_HEATING_OFF_SCHEDULE,
    ADVICE_HEATING_NEEDS_VENTILATION,
    ADVICE_MOLD_RISK_HIGH,
    ADVICE_FASTER_OUTDOORS,
    ADVICE_BRING_INSIDE_RAIN_NOW,
    ADVICE_BRING_INSIDE_RAIN_SOON,
    ADVICE_AVOID_RAIN,
    ADVICE_COVERED_RAIN_SLOW,
    ADVICE_SECURE_CLOTHES_WIND,
    ADVICE_BRING_INSIDE_SUNSET,
    ADVICE_COLD_SLOW_DRYING,
)

# Severity ranking (lower number = higher priority)
SEVERITY_CRITICAL = "critical"
SEVERITY_WARNING = "warning"
SEVERITY_ACTION = "action"
SEVERITY_INFO = "info"
SEVERITY_ORDER: dict[str, int] = {
    SEVERITY_CRITICAL: 0,
    SEVERITY_WARNING: 1,
    SEVERITY_ACTION: 2,
    SEVERITY_INFO: 3,
}

# Actionable recommendation types
ACTION_AC_DRY = "ac_dry"
ACTION_AC_HEAT = "ac_heat"
ACTION_FAN_ON = "fan_on"
ACTION_DEHUMIDIFIER_ON = "dehumidifier_on"
ACTION_HEATING_UP = "heating_up"
ACTION_HEATING_OFF = "heating_off"
ACTION_MANUAL_BOOST_ON = "manual_boost_on"

# Bus events
EVENT_SESSION_STARTED = "airdry_session_started"
EVENT_ESTIMATED_DRY = "airdry_estimated_dry"
EVENT_SEEMS_DRY = "airdry_seems_dry"
EVENT_RAIN_ALERT = "airdry_rain_alert"
EVENT_ADVICE_CHANGED = "airdry_advice_changed"
EVENT_SESSION_FINISHED = "airdry_session_finished"
EVENT_GOOD_TIME_TO_HANG = "airdry_good_time_to_hang"

# Services / Actions
SERVICE_START_DRYING = "start_drying"
SERVICE_MOVE_DRYING = "move_drying"
SERVICE_FINISH_DRYING = "finish_drying"
SERVICE_KEEP_DRYING = "keep_drying"
SERVICE_UPDATE_LOAD = "update_load"
SERVICE_EVALUATE = "evaluate"
SERVICE_GET_HISTORY = "get_history"
SERVICE_APPLY_RECOMMENDED_ACTION = "apply_recommended_action"
SERVICE_RESET_CALIBRATION = "reset_calibration"

# Finish feedback options (censoring-safe auto-calibration)
FEEDBACK_NONE = "none"
FEEDBACK_JUST_RIGHT = "just_right"
FEEDBACK_ALREADY_DRY = "already_dry"
FEEDBACK_STILL_DAMP = "still_damp"
FEEDBACK_OPTIONS: tuple[str, ...] = (
    FEEDBACK_NONE,
    FEEDBACK_JUST_RIGHT,
    FEEDBACK_ALREADY_DRY,
    FEEDBACK_STILL_DAMP,
)

# Service field names
ATTR_ENTRY_ID = "entry_id"
ATTR_ZONE = "zone"
ATTR_FROM_ZONE = "from_zone"
ATTR_TO_ZONE = "to_zone"
ATTR_LOAD_TYPE = "load_type"
ATTR_LOAD_SIZE = "load_size"
ATTR_SPIN_SPEED = "spin_speed"
ATTR_INITIAL_PROGRESS = "initial_progress"
ATTR_ACTION_TYPE = "action_type"
ATTR_SESSION_ID = "session_id"
ATTR_LABEL = "label"
ATTR_REPLACE_EXISTING = "replace_existing"
ATTR_FEEDBACK = "feedback"

# Hub configuration keys
CONF_NAME = "name"
CONF_WEATHER_ENTITY = "weather_entity"
CONF_FALLBACK_WEATHER_ENTITY = "fallback_weather_entity"
CONF_OUTDOOR_TEMP_SENSOR = "outdoor_temp_sensor"
CONF_OUTDOOR_HUMIDITY_SENSOR = "outdoor_humidity_sensor"
CONF_HEATING_SCHEDULE_ENTITY = "heating_schedule_entity"

# Hub options keys
CONF_DEFAULT_LOAD_TYPE = "default_load_type"
CONF_DEFAULT_SPIN_SPEED = "default_spin_speed"
CONF_UPDATE_INTERVAL = "update_interval"
CONF_RAIN_PROB_THRESHOLD = "rain_prob_threshold"
CONF_WIND_GUST_THRESHOLD = "wind_gust_threshold"
CONF_MOLD_RH_THRESHOLD = "mold_rh_threshold"
CONF_AUTO_CALIBRATION = "auto_calibration"

# Zone subentry keys
CONF_ZONE_TYPE = "zone_type"
CONF_AREA_ID = "area_id"
CONF_TEMP_SENSOR = "temp_sensor"
CONF_HUMIDITY_SENSOR = "humidity_sensor"
CONF_WINDOW_SENSORS = "window_sensors"
CONF_AC_ENTITY = "ac_entity"
CONF_HEATER_ENTITIES = "heater_entities"
CONF_FAN_ENTITIES = "fan_entities"
CONF_DEHUMIDIFIER_ENTITY = "dehumidifier_entity"
CONF_HAS_MANUAL_BOOST = "has_manual_boost"
CONF_ROOM_SIZE = "room_size"
CONF_WIND_EXPOSURE = "wind_exposure"
CONF_SUN_EXPOSURE = "sun_exposure"
CONF_CALIBRATION_FACTOR = "calibration_factor"

# Defaults & bounds
DEFAULT_HUB_NAME = "AirDry"
DEFAULT_UPDATE_INTERVAL = 10  # minutes
DEFAULT_RAIN_PROB_THRESHOLD = 60  # %
DEFAULT_WIND_GUST_THRESHOLD = 35.0  # km/h
DEFAULT_MOLD_RH_THRESHOLD = 70.0  # %
DEFAULT_CALIBRATION_FACTOR = 1.0
DEFAULT_ROOM_SIZE_M2 = 12.0
DEFAULT_AUTO_CALIBRATION = True
DEFAULT_TARGET_HEATING_TEMP = 23.0  # °C
DEFAULT_TARGET_AC_HEAT_TEMP = 21.5  # °C
MIN_CALIBRATION_FACTOR = 0.5
MAX_CALIBRATION_FACTOR = 2.0
MIN_EFFECTIVE_CALIBRATION_FACTOR = 0.25  # Manual and learned factor together
MIN_AUTO_CALIBRATION_FACTOR = 0.40
MAX_AUTO_CALIBRATION_FACTOR = 1.65
MAX_SESSIONS_PER_ZONE = 10
FORECAST_CACHE_TTL_MINUTES = 15
FORECAST_MAX_AGE_HOURS = 6  # Keep using the last forecast this long if updates fail
PASSIVE_SAVE_INTERVAL_MINUTES = 5
MAX_SIMULATION_HOURS = 48
MAX_INDOOR_HOURS = 72.0
MAX_ESTIMATE_HOURS = 168.0  # Longer estimates mean the load practically doesn't dry
MAX_DELTA_MINUTES = 120.0
DEBOUNCE_SECONDS = 5.0
DEBOUNCE_MAX_WAIT_SECONDS = 60.0  # Update by then even if sensors keep changing
STARTUP_SENSOR_GRACE_SECONDS = 90
SENSOR_HOLD_MINUTES = 15
DRY_LOAD_RAIN_LOOKAHEAD_HOURS = 6.0  # Warn about rain for dry loads still outside
RAIN_ALERT_REARM_MINUTES = 60  # Rain-free time before a load can alert again
MAX_CALIBRATION_SHARE_ELSEWHERE = 0.2  # Of a load's drying, done in other zones
STILL_DAMP_NEED = 1.15  # Drying that a still damp load needs, relative to what it got
MIN_FEEDBACK_HOURS = 0.5  # Feedback on shorter loads says nothing about estimates
MAX_HISTORY_LOADS = 100  # Finished loads that each hub remembers
ACCURACY_LOADS = 10  # Latest loads that a zone's accuracy is about

# When the humidity of a room tells that the laundry in it is dry
MIN_LAUNDRY_HUMIDITY_GM3 = 1.0  # What laundry has to add to the room's air to tell
DRY_ROOM_SHARE = 0.3  # Of the most it added, left once it's dry
DRY_ROOM_WINDOW_HOURS = 3.0  # How long the humidity has to stay that low
ROOM_FOLLOWS_OUTDOORS_HOURS = 3.0  # Time for most of a change outdoors to get into a room

# When to hang the next load
HANG_FROM_HOUR = 7  # Later starts are only suggested between these hours
HANG_UNTIL_HOUR = 22
WAIT_COST = 0.2  # Hours of drying that an hour of waiting has to save
MIN_WAIT_GAIN_HOURS = 1.0  # What waiting has to save on top of that
GOOD_TIME_REARM_MINUTES = 60  # Of waiting being better before a good time is announced again
