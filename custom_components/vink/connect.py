"""Connect Vink with this Home Assistant and with Pleje.

Vink learns that Home Assistant is there, and on request where to send an alarm if
it reaches no phone. Pleje is introduced with the key Home Assistant has for it, the
two exchange keys of their own afterwards.
"""

import asyncio
from collections.abc import Coroutine, Mapping
import logging
from typing import Any

import probatio as vol

from homeassistant.components import webhook
from homeassistant.components.notify import DOMAIN as NOTIFY_DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_API_KEY, CONF_URL, CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    VinkApiClient,
    VinkApiError,
    VinkAuthError,
    VinkConflictError,
    VinkConnectionError,
    VinkScopeError,
    VinkUnprocessableError,
)
from .const import (
    APP_HOME_ASSISTANT,
    CONF_CONNECT_PLEJE,
    CONF_FALLBACK,
    CONF_HOME_ASSISTANT_URL,
    CONF_NOTIFY_ENTITIES,
    CONF_PERMISSIONS,
    CONF_PLEJE_ENTRY,
    CONF_PLEJE_REPORTS,
    CONF_REPLACE_FALLBACK,
    CONF_REPLACE_PLEJE,
    PLEJE_DOMAIN,
)
from .fallback import answer_probe
from .helpers import browser_url, internal_url, normalize_url
from .models import VinkInfo

_LOGGER = logging.getLogger(__name__)

URL_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))


async def async_say_goodbye(hass: HomeAssistant, entry: ConfigEntry, *, forever: bool) -> None:
    """End everything Vink has from this Home Assistant, as far as it can be reached.

    Otherwise its alarms would go on, although nobody can resolve them anymore. If it is
    forever, Vink also forgets the webhook, where nobody listens then.
    """
    client = VinkApiClient(
        entry.data[CONF_URL], entry.data[CONF_API_KEY], async_get_clientsession(hass)
    )
    permissions = entry.data.get(CONF_PERMISSIONS)
    requests: list[Coroutine[Any, Any, Any]] = []
    if permissions is None or permissions.get("melden"):
        requests.append(client.async_put_alarms([]))
    if forever and (
        permissions is None or (permissions.get("ersatzweg") and CONF_WEBHOOK_ID in entry.data)
    ):
        requests.append(client.async_disconnect_app(APP_HOME_ASSISTANT))
    for err in await asyncio.gather(*requests, return_exceptions=True):
        if isinstance(err, VinkApiError):
            _LOGGER.warning(
                "Vink could not be told to forget the alarms of this Home Assistant, or how to "
                "reach it: %s",
                err,
            )
        elif isinstance(err, BaseException):
            raise err


def _error_key(err: VinkApiError, subject: str) -> str:
    """Return the form error for a connection of the fallback or Pleje."""
    if isinstance(err, VinkUnprocessableError):
        return f"{subject}_not_found"
    if isinstance(err, VinkConflictError):
        return f"{subject}_conflict"
    if isinstance(err, VinkScopeError):
        return "connect_not_allowed"
    if isinstance(err, VinkAuthError):
        return "invalid_auth"
    if isinstance(err, VinkConnectionError) and err.status is None:
        return "cannot_connect"
    return f"{subject}_failed"


class ConnectStep:
    """State of the 'connect' form, shared by the config and the options flow."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: VinkApiClient,
        info: VinkInfo,
        *,
        data: Mapping[str, Any],
        options: Mapping[str, Any],
    ) -> None:
        """Find out what is connected, and what could be."""
        self._hass = hass
        self._client = client
        # Set if this Home Assistant is the fallback already
        self._old_webhook_id: str | None = data.get(CONF_WEBHOOK_ID)
        self._webhook_id = self._old_webhook_id or webhook.async_generate_id()
        self._allow_fallback = info.allows("ersatzweg")
        self._fallback_default = self._old_webhook_id is not None
        self._skip_introduction = self._old_webhook_id is None and (
            info.freigaben is not None or info.funktionen.ersatzweg
        )
        self._suggested_url = data.get(CONF_HOME_ASSISTANT_URL) or internal_url(hass)
        self._suggested_entities: list[str] = options.get(CONF_NOTIFY_ENTITIES, [])
        self._offer_replace_fallback = False

        self._pleje_entries: list[ConfigEntry] = []
        if info.allows("pleje") and not info.funktionen.pleje:
            self._pleje_entries = [
                entry
                for entry in sorted(
                    hass.config_entries.async_entries(PLEJE_DOMAIN),
                    key=lambda entry: entry.created_at,
                    reverse=True,
                )
                if entry.state is ConfigEntryState.LOADED
                and entry.data.get(CONF_URL)
                and entry.data.get(CONF_API_KEY)
                # Pleje no longer accepts its key, for example after a reinstallation
                and not any(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
            ]
        self._offer_replace_pleje = False

        # What belongs into the config entry afterwards
        self.data: dict[str, Any] = {
            k: data[k]
            for k in (CONF_HOME_ASSISTANT_URL, CONF_WEBHOOK_ID)
            if not self._allow_fallback and k in data
        }
        self.options: dict[str, Any] = {}
        # Why Vink refused something or Pleje does not know it, in the words of Vink
        self.reason = ""

    @property
    def offered(self) -> bool:
        """Skip the form if this key cannot set up any connections."""
        return self._allow_fallback or bool(self._pleje_entries)

    @property
    def schema(self) -> vol.Schema:
        """Return the form with everything that can be connected."""
        fields: dict[vol.Marker, Any] = {}
        if self._allow_fallback:
            fields.update(
                {
                    vol.Required(CONF_FALLBACK, default=self._fallback_default): BooleanSelector(),
                    vol.Optional(
                        CONF_NOTIFY_ENTITIES,
                        description={"suggested_value": self._suggested_entities},
                    ): EntitySelector(EntitySelectorConfig(domain=NOTIFY_DOMAIN, multiple=True)),
                    vol.Optional(
                        CONF_HOME_ASSISTANT_URL,
                        description={"suggested_value": self._suggested_url},
                    ): URL_SELECTOR,
                }
            )
        if self._offer_replace_fallback:
            fields[vol.Required(CONF_REPLACE_FALLBACK, default=False)] = BooleanSelector()
        if self._pleje_entries:
            fields[vol.Required(CONF_CONNECT_PLEJE, default=False)] = BooleanSelector()
            if len(self._pleje_entries) > 1:
                fields[vol.Required(CONF_PLEJE_ENTRY, default=self._pleje_entries[0].entry_id)] = (
                    SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(value=entry.entry_id, label=entry.title)
                                for entry in self._pleje_entries
                            ],
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    )
                )
            fields[vol.Required(CONF_PLEJE_REPORTS, default=True)] = BooleanSelector()
            if self._offer_replace_pleje:
                fields[vol.Required(CONF_REPLACE_PLEJE, default=False)] = BooleanSelector()
        return vol.Schema(fields)

    async def async_submit(self, user_input: dict[str, Any]) -> dict[str, str]:
        """Connect what the user selected and return form errors.

        Home Assistant comes last. Once Vink knows its webhook, nothing can fail
        anymore that would leave the webhook behind without a config entry.
        """
        base_url: str | None = None
        if self._allow_fallback and user_input.get(CONF_FALLBACK):
            if not user_input.get(CONF_NOTIFY_ENTITIES):
                return {CONF_NOTIFY_ENTITIES: "notify_entities_missing"}
            base_url = normalize_url(user_input.get(CONF_HOME_ASSISTANT_URL, ""))
            if base_url is None:
                return {CONF_HOME_ASSISTANT_URL: "invalid_url"}

        if self._pleje_entries and user_input.get(CONF_CONNECT_PLEJE, False):
            try:
                if not await self._async_connect_pleje(user_input):
                    error = "pleje_one_way" if self.reason else "pleje_one_way_no_reason"
                    return {CONF_CONNECT_PLEJE: error}
            except VinkApiError as err:
                self.reason = err.message
                self._offer_replace_pleje |= isinstance(err, VinkConflictError)
                return {CONF_CONNECT_PLEJE: _error_key(err, "pleje")}

        if not self._allow_fallback:
            return {}
        if base_url is None:
            # An optional connection must not unset another installation's fallback.
            if self._skip_introduction:
                return {}
            return await self._async_connect_without_fallback()
        try:
            await self._async_connect_with_fallback(
                base_url, replace=user_input.get(CONF_REPLACE_FALLBACK, False)
            )
        except VinkApiError as err:
            self.reason = err.message
            self._offer_replace_fallback |= isinstance(err, VinkConflictError)
            field = (
                CONF_HOME_ASSISTANT_URL
                if isinstance(err, VinkUnprocessableError)
                else CONF_FALLBACK
            )
            return {field: _error_key(err, "fallback")}
        self.data = {CONF_WEBHOOK_ID: self._webhook_id, CONF_HOME_ASSISTANT_URL: base_url}
        self.options = {CONF_NOTIFY_ENTITIES: user_input[CONF_NOTIFY_ENTITIES]}
        return {}

    async def _async_connect_with_fallback(self, base_url: str, *, replace: bool) -> None:
        """Tell Vink where to send an alarm if it reaches no phone."""
        path = webhook.async_generate_path(self._webhook_id)
        with answer_probe(self._hass, self._webhook_id):
            await self._client.async_connect_home_assistant(
                link=browser_url(self._hass) or base_url,
                fallback_url=f"{base_url}{path}",
                replace=replace,
            )

    async def _async_connect_without_fallback(self) -> dict[str, str]:
        """Tell Vink that Home Assistant is there, and not the fallback (anymore)."""
        try:
            await self._client.async_connect_home_assistant(link=browser_url(self._hass))
        except VinkApiError as err:
            if self._old_webhook_id is not None:
                # Vink would go on sending alarms to a webhook where nobody listens
                self.reason = err.message
                return {CONF_FALLBACK: _error_key(err, "fallback")}
            # Vink only shows this connection, nothing depends on it
            _LOGGER.info("Vink does not list this Home Assistant as connected: %s", err)
        self.options = {CONF_NOTIFY_ENTITIES: []}
        return {}

    async def _async_connect_pleje(self, user_input: dict[str, Any]) -> bool:
        """Introduce Vink and Pleje to each other."""
        entry = next(
            (
                entry
                for entry in self._pleje_entries
                if entry.entry_id == user_input.get(CONF_PLEJE_ENTRY)
            ),
            self._pleje_entries[0],
        )
        # The key belongs to Home Assistant, Vink exchanges it for one of its own
        result = await self._client.async_connect_pleje(
            url=str(entry.data[CONF_URL]),
            api_key=str(entry.data[CONF_API_KEY]),
            reports=user_input.get(CONF_PLEJE_REPORTS, True),
            replace=user_input.get(CONF_REPLACE_PLEJE, False),
        )
        if not result.gegenseitig:
            self.reason = result.grund or ""
            return False
        # Do not connect Pleje a second time if Home Assistant fails afterwards
        self._pleje_entries = []
        return True
