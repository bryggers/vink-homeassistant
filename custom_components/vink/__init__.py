"""The Vink integration for Home Assistant."""

from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.hass_dict import HassKey

from .api import VinkApiClient
from .connect import async_say_goodbye
from .const import DOMAIN, PLATFORMS
from .coordinator import VinkCoordinator
from .data import VinkConfigEntry, VinkRuntimeData
from .entity import device_info
from .fallback import async_register_fallback
from .intent import async_register_assist_sentences
from .repairs import clear_entry_issues
from .reporter import VinkReporter, async_remove_storage
from .services import async_setup_services
from .startup import async_watch_startup

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_KEY_ASSIST_UNSUB: HassKey[CALLBACK_TYPE] = HassKey(f"{DOMAIN}_assist_unsub")


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Vink component and register domain actions."""
    async_watch_startup(hass)
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: VinkConfigEntry) -> bool:
    """Set up Vink from a config entry.

    This succeeds even if Vink does not answer. Alarms of Home Assistant have to find
    their way to a phone then as well, and nobody else would take care of that.
    """
    client = VinkApiClient(
        entry.data[CONF_URL], entry.data[CONF_API_KEY], async_get_clientsession(hass)
    )
    coordinator = VinkCoordinator(hass, entry, client)
    await coordinator.async_refresh()
    reporter = VinkReporter(hass, entry, coordinator)
    entry.runtime_data = VinkRuntimeData(coordinator=coordinator, reporter=reporter)

    @callback
    def _update_device() -> None:
        """Keep version and address of the device up to date."""
        data = coordinator.data_or_none
        dr.async_get(hass).async_get_or_create_from_info(
            config_entry_id=entry.entry_id,
            device_info=device_info(entry, data.info if data is not None else None),
        )

    _update_device()
    entry.async_on_unload(coordinator.async_add_listener(_update_device))
    coordinator.async_follow_maintenance()
    async_register_fallback(hass, entry)
    await reporter.async_start()

    if _KEY_ASSIST_UNSUB not in hass.data and (
        unsubscribe := async_register_assist_sentences(hass)
    ):
        hass.data[_KEY_ASSIST_UNSUB] = unsubscribe

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Last, so that no event arrives before the event entity listens
    coordinator.async_start_sse()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: VinkConfigEntry) -> bool:
    """Unload a Vink config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    others = [
        other
        for other in hass.config_entries.async_loaded_entries(DOMAIN)
        if other.entry_id != entry.entry_id
    ]
    if unload_ok and not others and (unsubscribe := hass.data.pop(_KEY_ASSIST_UNSUB, None)):
        unsubscribe()
    if unload_ok and entry.disabled_by is not None:
        # First of all, or it would report everything once more
        await entry.runtime_data.reporter.async_stop()
        await async_say_goodbye(hass, entry, forever=False)
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: VinkConfigEntry) -> None:
    """Clean up what the integration has left outside of the config entry."""
    clear_entry_issues(hass, entry.entry_id)
    await async_remove_storage(hass, entry.entry_id)
    await async_say_goodbye(hass, entry, forever=True)
