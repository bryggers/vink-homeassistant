"""Config flow for the Vink integration."""

from collections.abc import Mapping
import logging
from typing import Any

import probatio as vol

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN, SensorDeviceClass
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_USER,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import (
    CONF_API_KEY,
    CONF_URL,
    CONF_WEBHOOK_ID,
    PERCENTAGE,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    DeviceSelector,
    DeviceSelectorConfig,
    EntityFilterSelectorConfig,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    VinkApiClient,
    VinkApiError,
    VinkAuthError,
    VinkNotFoundError,
    VinkRedirectError,
    VinkScopeError,
    VinkWrongAppError,
)
from .connect import URL_SELECTOR, ConnectStep
from .const import (
    CONF_BATTERIES,
    CONF_BATTERY_EXCLUDE,
    CONF_BATTERY_THRESHOLD,
    CONF_DEVICE_EXCLUDE,
    CONF_DEVICE_MINUTES,
    CONF_DEVICES,
    CONF_HOME_ASSISTANT_URL,
    CONF_MAINTENANCE_MINUTES,
    CONF_PERMISSIONS,
    CONF_POLLING_INTERVAL,
    CONF_RECORD_DETAILS,
    CONF_REPAIRS,
    CONF_SENSOR_DELAY,
    CONF_SENSORS,
    DEFAULT_BATTERY_THRESHOLD,
    DEFAULT_DEVICE_MINUTES,
    DEFAULT_MAINTENANCE_MINUTES,
    DEFAULT_POLLING_INTERVAL,
    DEFAULT_SENSOR_DELAY,
    DOMAIN,
    EXAMPLE_URL,
    MAX_BATTERY_THRESHOLD,
    MAX_DEVICE_MINUTES,
    MAX_MAINTENANCE,
    MAX_POLLING_INTERVAL,
    MAX_SENSOR_DELAY,
    MIN_BATTERY_THRESHOLD,
    MIN_DEVICE_MINUTES,
    MIN_POLLING_INTERVAL,
    SCOPE_HOUSEHOLD,
)
from .data import VinkConfigEntry
from .entity import instance_name
from .helpers import normalize_url, whole_minutes
from .models import VinkInfo
from .pairing import Pairing, PairingError

_LOGGER = logging.getLogger(__name__)

API_KEY_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_URL): URL_SELECTOR,
        vol.Optional(CONF_API_KEY): API_KEY_SELECTOR,
    }
)

RECONFIGURE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_URL): URL_SELECTOR,
        vol.Required(CONF_API_KEY): API_KEY_SELECTOR,
    }
)

REAUTH_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_API_KEY): API_KEY_SELECTOR,
    }
)


def _number(minimum: int, maximum: int, unit: str, step: int = 1) -> vol.All[Any]:
    """Return a field for a whole number, the frontend sends all numbers as floats."""
    return vol.All(
        NumberSelector(
            NumberSelectorConfig(
                min=minimum,
                max=maximum,
                step=step,
                mode=NumberSelectorMode.BOX,
                unit_of_measurement=unit,
            )
        ),
        vol.Coerce(int),
    )


SETTINGS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_MAINTENANCE_MINUTES, default=DEFAULT_MAINTENANCE_MINUTES): _number(
            1, whole_minutes(MAX_MAINTENANCE), UnitOfTime.MINUTES
        ),
        vol.Optional(CONF_RECORD_DETAILS, default=False): BooleanSelector(),
        vol.Required(CONF_POLLING_INTERVAL, default=DEFAULT_POLLING_INTERVAL): _number(
            MIN_POLLING_INTERVAL, MAX_POLLING_INTERVAL, UnitOfTime.SECONDS, step=10
        ),
    }
)


@callback
def _async_report_schema(hass: HomeAssistant) -> vol.Schema:
    """Return the form for what Home Assistant reports on its own."""
    own_sensors = [
        entity.entity_id
        for entity in er.async_get(hass).entities.values()
        if entity.platform == DOMAIN and entity.domain == BINARY_SENSOR_DOMAIN
    ]
    with_battery = [
        EntityFilterSelectorConfig(domain=domain, device_class=SensorDeviceClass.BATTERY)
        for domain in (SENSOR_DOMAIN, BINARY_SENSOR_DOMAIN)
    ]
    return vol.Schema(
        {
            vol.Optional(CONF_SENSORS): EntitySelector(
                EntitySelectorConfig(
                    domain=BINARY_SENSOR_DOMAIN, exclude_entities=own_sensors, multiple=True
                )
            ),
            vol.Required(CONF_SENSOR_DELAY, default=DEFAULT_SENSOR_DELAY): _number(
                0, MAX_SENSOR_DELAY, UnitOfTime.SECONDS
            ),
            vol.Required(CONF_BATTERIES, default=False): BooleanSelector(),
            vol.Required(CONF_BATTERY_THRESHOLD, default=DEFAULT_BATTERY_THRESHOLD): _number(
                MIN_BATTERY_THRESHOLD, MAX_BATTERY_THRESHOLD, PERCENTAGE
            ),
            vol.Optional(CONF_BATTERY_EXCLUDE): DeviceSelector(
                DeviceSelectorConfig(entity=with_battery, multiple=True)
            ),
            vol.Required(CONF_DEVICES, default=False): BooleanSelector(),
            vol.Required(CONF_DEVICE_MINUTES, default=DEFAULT_DEVICE_MINUTES): _number(
                MIN_DEVICE_MINUTES, MAX_DEVICE_MINUTES, UnitOfTime.MINUTES
            ),
            vol.Optional(CONF_DEVICE_EXCLUDE): DeviceSelector(DeviceSelectorConfig(multiple=True)),
            vol.Required(CONF_REPAIRS, default=False): BooleanSelector(),
        }
    )


class VinkConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Vink."""

    VERSION = 1
    MINOR_VERSION = 1

    _pairing: Pairing

    # Set as soon as the server has been asked who it is
    _info: VinkInfo
    _data: dict[str, Any]
    _connect: ConnectStep

    def _client(self, url: str, api_key: str) -> VinkApiClient:
        return VinkApiClient(url, api_key, async_get_clientsession(self.hass))

    async def _async_validate_connection(self, url: str, api_key: str) -> str | None:
        """Ask the server who it is, keep the answer or return an error."""
        try:
            self._info = await self._client(url, api_key).async_get_info()
        except VinkScopeError:
            return "insufficient_scope"
        except VinkAuthError:
            return "invalid_auth"
        except VinkWrongAppError, VinkNotFoundError:
            return "not_vink"
        except VinkRedirectError:
            # The form to sign in again has no field for the address
            return "redirected_reauth" if self.source == SOURCE_REAUTH else "redirected"
        except VinkApiError:
            return "cannot_connect"
        except Exception as err:
            # The exception text may contain credentials.
            _LOGGER.error(  # noqa: TRY400
                "Unexpected %s while connecting to Vink at %s", type(err).__name__, url
            )
            return "unknown"
        if self._info.bereich != SCOPE_HOUSEHOLD:
            return "insufficient_scope"
        if self.source == SOURCE_USER:
            # A form left open in another window must not block a new attempt.
            for flow in self._async_in_progress(match_context={"unique_id": self._info.instanz_id}):
                if flow["context"]["source"] == SOURCE_USER:
                    self.hass.config_entries.flow.async_abort(flow["flow_id"])
        await self.async_set_unique_id(self._info.instanz_id, raise_on_progress=False)
        return None

    async def _async_validate_input(
        self, url: str | None, api_key: str
    ) -> tuple[dict[str, str], dict[str, Any]]:
        """Validate address and key, return form errors and the cleaned input."""
        if url is None:
            return {CONF_URL: "invalid_url"}, {}
        if error := await self._async_validate_connection(url, api_key):
            return {"base": error}, {}
        data: dict[str, Any] = {CONF_URL: url, CONF_API_KEY: api_key}
        if self._info.freigaben is not None:
            data[CONF_PERMISSIONS] = self._info.freigaben
        return {}, data

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Connect by address, optionally with an existing key."""
        if user_input is None:
            return self._show_user(None, {})
        url = normalize_url(user_input[CONF_URL])
        if url is None:
            return self._show_user(None, {CONF_URL: "invalid_url"})
        if api_key := user_input.get(CONF_API_KEY, "").strip():
            return await self._async_use_key(url, api_key)

        self._async_abort_entries_match({CONF_URL: url})
        try:
            self._pairing = await Pairing.async_start(async_get_clientsession(self.hass), url)
        except PairingError as err:
            return self._show_user(url, {"base": str(err)})
        return await self.async_step_pair()

    async def _async_use_key(self, url: str, api_key: str) -> ConfigFlowResult:
        """Check both manual and approved keys before continuing setup."""
        errors, self._data = await self._async_validate_input(url, api_key)
        if errors:
            return self._show_user(url, errors)
        self._abort_if_unique_id_configured()
        self._connect = ConnectStep(
            self.hass,
            self._client(self._data[CONF_URL], self._data[CONF_API_KEY]),
            self._info,
            data={},
            options={},
        )
        if not self._connect.offered:
            return self.async_create_entry(title=instance_name(self._info), data=self._data)
        return await self.async_step_connect()

    def _show_user(self, url: str | None, errors: dict[str, str]) -> ConfigFlowResult:
        """Only suggest the validated address, never the key."""
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                USER_SCHEMA, {CONF_URL: url} if url else None
            ),
            errors=errors,
            description_placeholders={"example_url": EXAMPLE_URL},
        )

    async def async_step_pair(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Wait for the user to confirm the same number in the app."""
        pairing = self._pairing
        errors: dict[str, str] = {}
        if user_input is not None:
            self._async_abort_entries_match({CONF_URL: pairing.url})
            try:
                api_key = await pairing.async_redeem(async_get_clientsession(self.hass))
            except PairingError as err:
                errors["base"] = str(err)
                if errors["base"] not in ("pair_pending", "pair_rate_limit", "cannot_connect"):
                    del self._pairing
                    return self._show_user(pairing.url, errors)
            else:
                del self._pairing
                return await self._async_use_key(pairing.url, api_key)

        return self.async_show_form(
            step_id="pair",
            errors=errors,
            description_placeholders={
                "user_code": pairing.user_code,
                "url": f"{pairing.url}/home-assistant?code={pairing.user_code}",
            },
        )

    async def async_step_connect(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Connect Vink with Home Assistant and Pleje."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await self._connect.async_submit(user_input)
            if not errors:
                return self.async_create_entry(
                    title=instance_name(self._info),
                    data={**self._data, **self._connect.data},
                    options=self._connect.options,
                )

        return self.async_show_form(
            step_id="connect",
            data_schema=self.add_suggested_values_to_schema(self._connect.schema, user_input),
            errors=errors,
            description_placeholders={"reason": self._connect.reason},
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Initiate re-authentication when the API key is rejected or revoked."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle re-authentication confirmation with a new API key."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors, data = await self._async_validate_input(
                normalize_url(entry.data[CONF_URL]), user_input[CONF_API_KEY].strip()
            )
            if not errors:
                self._abort_if_unique_id_mismatch(reason="wrong_instance")
                if CONF_PERMISSIONS in entry.data:
                    data[CONF_PERMISSIONS] = self._info.freigaben
                return self.async_update_reload_and_abort(entry, data_updates=data)

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=REAUTH_SCHEMA,
            errors=errors,
            description_placeholders={"url": entry.data[CONF_URL]},
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of URL and API key."""
        entry = self._get_reconfigure_entry()
        url = normalize_url((user_input or entry.data)[CONF_URL])
        errors: dict[str, str] = {}
        if user_input is not None:
            errors, updates = await self._async_validate_input(
                url, user_input[CONF_API_KEY].strip()
            )
            if not errors:
                self._abort_if_unique_id_mismatch(reason="wrong_instance")
                if CONF_PERMISSIONS in entry.data:
                    updates[CONF_PERMISSIONS] = self._info.freigaben
                return self.async_update_reload_and_abort(
                    entry, title=instance_name(self._info), data_updates=updates
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                RECONFIGURE_SCHEMA, {CONF_URL: url} if url else None
            ),
            errors=errors,
            description_placeholders={"example_url": EXAMPLE_URL},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> VinkOptionsFlow:
        """Create the Vink options flow."""
        return VinkOptionsFlow()


class VinkOptionsFlow(OptionsFlowWithReload):
    """Handle Vink options with automatic entry reload on save."""

    config_entry: VinkConfigEntry
    # Set before the menu offers the connect step
    _connect: ConnectStep

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show what can be changed, connections only while Vink answers."""
        menu = ["report", "settings"]
        client = VinkApiClient(
            self.config_entry.data[CONF_URL],
            self.config_entry.data[CONF_API_KEY],
            async_get_clientsession(self.hass),
        )
        try:
            info = await client.async_get_info()
        except VinkApiError as err:
            _LOGGER.debug("Not offering connections, Vink does not answer: %s", err)
        else:
            self._connect = ConnectStep(
                self.hass,
                client,
                info,
                data=self.config_entry.data,
                options=self.config_entry.options,
            )
            if self._connect.offered:
                menu.append("connect")
            if not info.allows("melden"):
                menu.remove("report")
        return self.async_show_menu(step_id="init", menu_options=menu)

    async def async_step_report(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose what Home Assistant reports to Vink on its own."""
        if user_input is not None:
            # A field that was emptied is missing from the input
            return self._async_save(
                {
                    CONF_SENSORS: [],
                    CONF_BATTERY_EXCLUDE: [],
                    CONF_DEVICE_EXCLUDE: [],
                    **user_input,
                }
            )

        return self.async_show_form(
            step_id="report",
            data_schema=self.add_suggested_values_to_schema(
                _async_report_schema(self.hass), self.config_entry.options
            ),
        )

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage general options."""
        if user_input is not None:
            return self._async_save(user_input)

        return self.async_show_form(
            step_id="settings",
            data_schema=self.add_suggested_values_to_schema(
                SETTINGS_SCHEMA, self.config_entry.options
            ),
        )

    async def async_step_connect(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Connect Vink with Home Assistant and Pleje, or end that."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await self._connect.async_submit(user_input)
            if not errors:
                kept = {
                    key: value
                    for key, value in self.config_entry.data.items()
                    if key not in (CONF_WEBHOOK_ID, CONF_HOME_ASSISTANT_URL)
                }
                self.hass.config_entries.async_update_entry(
                    self.config_entry, data={**kept, **self._connect.data}
                )
                return self._async_save(self._connect.options)

        return self.async_show_form(
            step_id="connect",
            data_schema=self.add_suggested_values_to_schema(self._connect.schema, user_input),
            errors=errors,
            description_placeholders={"reason": self._connect.reason},
        )

    @callback
    def _async_save(self, changes: dict[str, Any]) -> ConfigFlowResult:
        """Save the options of one step and keep the others."""
        return self.async_create_entry(data={**self.config_entry.options, **changes})
