"""Config flow, options flow, and zone subentry flow for AirDry."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentry,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import selector

from .const import (
    CONF_AC_ENTITY,
    CONF_AREA_ID,
    CONF_AUTO_CALIBRATION,
    CONF_CALIBRATION_FACTOR,
    CONF_DEFAULT_LOAD_TYPE,
    CONF_DEFAULT_SPIN_SPEED,
    CONF_DEHUMIDIFIER_ENTITY,
    CONF_FALLBACK_WEATHER_ENTITY,
    CONF_FAN_ENTITIES,
    CONF_HAS_MANUAL_BOOST,
    CONF_HEATER_ENTITIES,
    CONF_HEATING_SCHEDULE_ENTITY,
    CONF_HUMIDITY_SENSOR,
    CONF_MOLD_RH_THRESHOLD,
    CONF_NAME,
    CONF_OUTDOOR_HUMIDITY_SENSOR,
    CONF_OUTDOOR_TEMP_SENSOR,
    CONF_RAIN_PROB_THRESHOLD,
    CONF_ROOM_SIZE,
    CONF_SUN_EXPOSURE,
    CONF_TEMP_SENSOR,
    CONF_UPDATE_INTERVAL,
    CONF_WEATHER_ENTITY,
    CONF_WIND_EXPOSURE,
    CONF_WIND_GUST_THRESHOLD,
    CONF_WINDOW_SENSORS,
    CONF_ZONE_TYPE,
    DEFAULT_AUTO_CALIBRATION,
    DEFAULT_CALIBRATION_FACTOR,
    DEFAULT_HUB_NAME,
    DEFAULT_MOLD_RH_THRESHOLD,
    DEFAULT_RAIN_PROB_THRESHOLD,
    DEFAULT_ROOM_SIZE_M2,
    DEFAULT_SPIN_SPEED,
    DEFAULT_UPDATE_INTERVAL,
    DEFAULT_WIND_GUST_THRESHOLD,
    DOMAIN,
    LOAD_NORMAL,
    LOAD_TYPES,
    MAX_CALIBRATION_FACTOR,
    MAX_SPIN_SPEED,
    MIN_CALIBRATION_FACTOR,
    MIN_SPIN_SPEED,
    SUBENTRY_TYPE_ZONE,
    SUN_EXPOSURE_OPTIONS,
    SUN_FULL,
    WIND_EXPOSED,
    WIND_EXPOSURE_OPTIONS,
    ZONE_TYPE_INDOOR,
    ZONE_TYPES,
)
from .coordinator import zone_identifier


def _hub_schema(include_name: bool = True) -> vol.Schema:
    fields: dict[Any, Any] = {}
    if include_name:
        fields[vol.Required(CONF_NAME, default=DEFAULT_HUB_NAME)] = selector.TextSelector()
    fields.update(
        {
            vol.Required(CONF_WEATHER_ENTITY): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="weather")
            ),
            vol.Optional(CONF_FALLBACK_WEATHER_ENTITY): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="weather")
            ),
            vol.Optional(CONF_OUTDOOR_TEMP_SENSOR): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="temperature")
            ),
            vol.Optional(CONF_OUTDOOR_HUMIDITY_SENSOR): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="humidity")
            ),
            vol.Optional(CONF_HEATING_SCHEDULE_ENTITY): selector.EntitySelector(
                selector.EntitySelectorConfig(domain=["schedule", "binary_sensor"])
            ),
        }
    )
    return vol.Schema(fields)


def _zone_base_schema() -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_NAME): selector.TextSelector(),
            vol.Required(CONF_ZONE_TYPE, default=ZONE_TYPE_INDOOR): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=list(ZONE_TYPES),
                    translation_key="zone_type",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Optional(CONF_AREA_ID): selector.AreaSelector(),
        }
    )


def _indoor_schema(include_meta: bool = False) -> vol.Schema:
    fields: dict[Any, Any] = {}
    if include_meta:
        fields[vol.Required(CONF_NAME)] = selector.TextSelector()
        fields[vol.Optional(CONF_AREA_ID)] = selector.AreaSelector()
    fields.update(
        {
            vol.Required(CONF_TEMP_SENSOR): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="temperature")
            ),
            vol.Required(CONF_HUMIDITY_SENSOR): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="humidity")
            ),
            vol.Optional(CONF_ROOM_SIZE, default=DEFAULT_ROOM_SIZE_M2): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=2,
                    max=200,
                    step=0.5,
                    unit_of_measurement="m²",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(CONF_WINDOW_SENSORS): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="binary_sensor", multiple=True)
            ),
            vol.Optional(CONF_AC_ENTITY): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="climate")
            ),
            vol.Optional(CONF_HEATER_ENTITIES): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="climate", multiple=True)
            ),
            vol.Optional(CONF_FAN_ENTITIES): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="fan", multiple=True)
            ),
            vol.Optional(CONF_DEHUMIDIFIER_ENTITY): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="humidifier")
            ),
            vol.Optional(CONF_HAS_MANUAL_BOOST, default=False): selector.BooleanSelector(),
            vol.Optional(
                CONF_CALIBRATION_FACTOR, default=DEFAULT_CALIBRATION_FACTOR
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=MIN_CALIBRATION_FACTOR,
                    max=MAX_CALIBRATION_FACTOR,
                    step=0.05,
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
        }
    )
    return vol.Schema(fields)


def _outdoor_schema(include_meta: bool = False) -> vol.Schema:
    fields: dict[Any, Any] = {}
    if include_meta:
        fields[vol.Required(CONF_NAME)] = selector.TextSelector()
        fields[vol.Optional(CONF_AREA_ID)] = selector.AreaSelector()
    fields.update(
        {
            vol.Optional(CONF_TEMP_SENSOR): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="temperature")
            ),
            vol.Optional(CONF_HUMIDITY_SENSOR): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="humidity")
            ),
            vol.Required(CONF_WIND_EXPOSURE, default=WIND_EXPOSED): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=list(WIND_EXPOSURE_OPTIONS),
                    translation_key="wind_exposure",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(CONF_SUN_EXPOSURE, default=SUN_FULL): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=list(SUN_EXPOSURE_OPTIONS),
                    translation_key="sun_exposure",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Optional(
                CONF_CALIBRATION_FACTOR, default=DEFAULT_CALIBRATION_FACTOR
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=MIN_CALIBRATION_FACTOR,
                    max=MAX_CALIBRATION_FACTOR,
                    step=0.05,
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
        }
    )
    return vol.Schema(fields)


class AirDryConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle initial setup for an AirDry hub."""

    VERSION = 1
    MINOR_VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Configure the AirDry hub."""
        if user_input is not None:
            title = str(user_input[CONF_NAME]).strip() or DEFAULT_HUB_NAME
            await self.async_set_unique_id(f"{DOMAIN}_{title.lower().replace(' ', '_')}")
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title=title, data=user_input)

        return self.async_show_form(step_id="user", data_schema=_hub_schema())

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the weather, outdoor sensor, and heating entities of a hub."""
        entry = self._get_reconfigure_entry()
        if user_input is not None:
            # Replace all entities, so that clearing an optional one removes it.
            # The update listener reloads the entry.
            self.hass.config_entries.async_update_entry(
                entry,
                data={CONF_NAME: entry.data.get(CONF_NAME, entry.title), **user_input},
            )
            return self.async_abort(reason="reconfigure_successful")

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                _hub_schema(include_name=False), entry.data
            ),
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow handler."""
        return AirDryOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return supported subentry types."""
        return {SUBENTRY_TYPE_ZONE: AirDryZoneSubentryFlow}


class AirDryOptionsFlow(OptionsFlow):
    """Handle global AirDry hub options."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manage hub options."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        current = {
            CONF_DEFAULT_LOAD_TYPE: self.config_entry.options.get(
                CONF_DEFAULT_LOAD_TYPE, LOAD_NORMAL
            ),
            CONF_DEFAULT_SPIN_SPEED: self.config_entry.options.get(
                CONF_DEFAULT_SPIN_SPEED, DEFAULT_SPIN_SPEED
            ),
            CONF_UPDATE_INTERVAL: self.config_entry.options.get(
                CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL
            ),
            CONF_RAIN_PROB_THRESHOLD: self.config_entry.options.get(
                CONF_RAIN_PROB_THRESHOLD, DEFAULT_RAIN_PROB_THRESHOLD
            ),
            CONF_WIND_GUST_THRESHOLD: self.config_entry.options.get(
                CONF_WIND_GUST_THRESHOLD, DEFAULT_WIND_GUST_THRESHOLD
            ),
            CONF_MOLD_RH_THRESHOLD: self.config_entry.options.get(
                CONF_MOLD_RH_THRESHOLD, DEFAULT_MOLD_RH_THRESHOLD
            ),
            CONF_AUTO_CALIBRATION: self.config_entry.options.get(
                CONF_AUTO_CALIBRATION, DEFAULT_AUTO_CALIBRATION
            ),
        }
        schema = vol.Schema(
            {
                vol.Required(CONF_DEFAULT_LOAD_TYPE): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=list(LOAD_TYPES),
                        translation_key="load_type",
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Required(CONF_DEFAULT_SPIN_SPEED): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=MIN_SPIN_SPEED,
                        max=MAX_SPIN_SPEED,
                        step=100,
                        unit_of_measurement="rpm",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(CONF_UPDATE_INTERVAL): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1,
                        max=60,
                        step=1,
                        unit_of_measurement="min",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(CONF_RAIN_PROB_THRESHOLD): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=10,
                        max=100,
                        step=5,
                        unit_of_measurement="%",
                        mode=selector.NumberSelectorMode.SLIDER,
                    )
                ),
                vol.Required(CONF_WIND_GUST_THRESHOLD): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=10,
                        max=100,
                        step=1,
                        unit_of_measurement="km/h",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(CONF_MOLD_RH_THRESHOLD): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=55,
                        max=95,
                        step=1,
                        unit_of_measurement="%",
                        mode=selector.NumberSelectorMode.SLIDER,
                    )
                ),
                vol.Required(CONF_AUTO_CALIBRATION): selector.BooleanSelector(),
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(schema, current),
        )


class AirDryZoneSubentryFlow(ConfigSubentryFlow):
    """Add and reconfigure AirDry drying zones as config subentries."""

    def __init__(self) -> None:
        self._base_data: dict[str, Any] = {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Step 1: choose zone name, type, and optional Home Assistant area."""
        errors: dict[str, str] = {}
        if user_input is not None and self._name_in_use(user_input[CONF_NAME]):
            errors[CONF_NAME] = "name_in_use"
        elif user_input is not None:
            self._base_data = dict(user_input)
            if user_input[CONF_ZONE_TYPE] == ZONE_TYPE_INDOOR:
                return await self.async_step_indoor()
            return await self.async_step_outdoor()

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                _zone_base_schema(), user_input or {}
            ),
            errors=errors,
        )

    def _name_in_use(self, name: str, own_id: str | None = None) -> bool:
        """Return whether another zone of the hub has this name.

        Actions accept zone names in any case, so names have to differ by more.
        """
        return any(
            sub.subentry_id != own_id and sub.title.lower() == name.strip().lower()
            for sub in self._get_entry().subentries.values()
        )

    async def async_step_indoor(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Step 2 for indoor rooms."""
        if user_input is not None:
            combined = {**self._base_data, **user_input}
            title = str(combined.pop(CONF_NAME)).strip()
            return self.async_create_entry(title=title, data=combined)

        return self.async_show_form(step_id="indoor", data_schema=_indoor_schema())

    async def async_step_outdoor(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Step 2 for outdoor and covered-outdoor zones."""
        if user_input is not None:
            combined = {**self._base_data, **user_input}
            title = str(combined.pop(CONF_NAME)).strip()
            return self.async_create_entry(title=title, data=combined)

        return self.async_show_form(step_id="outdoor", data_schema=_outdoor_schema())

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Reconfigure an existing drying zone subentry."""
        subentry = self._get_reconfigure_subentry()
        zone_type = str(subentry.data.get(CONF_ZONE_TYPE, ZONE_TYPE_INDOOR))

        errors: dict[str, str] = {}
        if (
            user_input is not None
            and user_input[CONF_NAME] != subentry.title
            and self._name_in_use(user_input[CONF_NAME], subentry.subentry_id)
        ):
            errors[CONF_NAME] = "name_in_use"
        elif user_input is not None:
            title = str(user_input.pop(CONF_NAME)).strip() or subentry.title
            updated_data = {CONF_ZONE_TYPE: zone_type, **user_input}
            self._move_device(subentry, updated_data.get(CONF_AREA_ID))
            return self.async_update_and_abort(
                self._get_entry(),
                subentry,
                title=title,
                data=updated_data,
            )

        base_schema = (
            _indoor_schema(include_meta=True)
            if zone_type == ZONE_TYPE_INDOOR
            else _outdoor_schema(include_meta=True)
        )
        suggested = user_input or {CONF_NAME: subentry.title, **subentry.data}
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(base_schema, suggested),
            errors=errors,
        )

    @callback
    def _move_device(self, subentry: ConfigSubentry, area_id: str | None) -> None:
        """Move the zone's device if its area was changed here.

        Home Assistant only uses the area of an integration for new devices.
        """
        if area_id == subentry.data.get(CONF_AREA_ID):
            return
        registry = dr.async_get(self.hass)
        entry_id = self._get_entry().entry_id
        identifier = zone_identifier(entry_id, subentry.subentry_id)
        for device in dr.async_entries_for_config_entry(registry, entry_id):
            if identifier in device.identifiers:
                registry.async_update_device(device.id, area_id=area_id)
