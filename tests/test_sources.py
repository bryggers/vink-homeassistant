"""Tests for the alarms Home Assistant finds on its own."""

from dataclasses import replace
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockModule, mock_integration
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.vink.const import (
    CONF_BATTERIES,
    CONF_BATTERY_EXCLUDE,
    CONF_BATTERY_THRESHOLD,
    CONF_DEVICE_EXCLUDE,
    CONF_DEVICE_MINUTES,
    CONF_DEVICES,
    CONF_REPAIRS,
    CONF_SENSOR_DELAY,
    CONF_SENSORS,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_FRIENDLY_NAME,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.network import NoURLAvailableError

from .conftest import HA_URL, advance, finish_start, make_entry, requests, restart, setup_entry

INTEGRATION_NAMES = {"hue": "Philips Hue", "sonos": "Sonos"}

pytestmark = pytest.mark.usefixtures("disable_sse")


@pytest.fixture(autouse=True)
async def german_house(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Use a known time, the German language, and an address for links."""
    freezer.move_to("2026-12-22T01:00:00+00:00")
    await hass.config.async_update(language="de", country="DE", external_url=HA_URL)


class House:
    """Shortcuts to build devices, and to see which alarms Vink gets."""

    def __init__(
        self,
        hass: HomeAssistant,
        aioclient_mock: AiohttpClientMocker,
        freezer: FrozenDateTimeFactory,
    ) -> None:
        """Start with one integration that works."""
        self.hass = hass
        self.mock = aioclient_mock
        self.freezer = freezer
        self.hub = self.add_integration("hue", "Hue Bridge")

    def add_integration(
        self, domain: str, title: str, state: ConfigEntryState = ConfigEntryState.LOADED
    ) -> MockConfigEntry:
        """Add an entry of another integration, which does nothing."""
        manifest = {"name": INTEGRATION_NAMES.get(domain, domain)}
        module = MockModule(
            domain, async_unload_entry=AsyncMock(return_value=None), partial_manifest=manifest
        )
        mock_integration(self.hass, module)
        entry = MockConfigEntry(domain=domain, title=title, state=state)
        entry.add_to_hass(self.hass)
        return entry

    def add_device(
        self,
        name: str,
        entry: MockConfigEntry | None = None,
        area: str | None = None,
        **entities: str,
    ) -> str:
        """Add a device with entities, given as kind and state, and return its ID."""
        entry = entry or self.hub
        devices = dr.async_get(self.hass)
        device = devices.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(entry.domain, name)}, name=name
        )
        if area is not None:
            area_id = ar.async_get(self.hass).async_get_or_create(area).id
            devices.async_update_device(device.id, area_id=area_id)
        for kind, state in entities.items():
            self.add_entity(device.id, kind, state, entry)
        return device.id

    def add_entity(self, device_id: str | None, kind: str, state: str, entry: Any) -> str:
        """Add an entity whose kind tells its domain and device class."""
        domain, _, device_class = kind.partition("__")
        entity = er.async_get(self.hass).async_get_or_create(
            domain,
            entry.domain,
            f"{device_id}_{kind}",
            config_entry=entry,
            device_id=device_id,
            original_device_class=device_class or None,
        )
        self.set(entity.entity_id, state)
        return entity.entity_id

    def entity(self, device_id: str, kind: str) -> str:
        """Return the entity of a device."""
        domain, _, _ = kind.partition("__")
        entities = er.async_entries_for_device(er.async_get(self.hass), device_id)
        return next(
            entity.entity_id
            for entity in entities
            if entity.domain == domain and entity.unique_id.endswith(kind)
        )

    def set(self, entity_id: str, state: str, **attributes: Any) -> None:
        """Set a state."""
        self.hass.states.async_set(entity_id, state, attributes)

    async def start(self, **options: Any) -> MockConfigEntry:
        """Set up Vink with these options."""
        entry = make_entry(options=options)
        await setup_entry(self.hass, self.mock, entry)
        await self.wait(2)
        return entry

    async def wait(self, delta: timedelta | float) -> None:
        """Let time pass minute by minute, and the report about it arrive."""
        left = delta.total_seconds() if isinstance(delta, timedelta) else delta
        while left > 0:
            await advance(self.hass, self.freezer, min(left, 60))
            left -= 60
        await advance(self.hass, self.freezer, 2)

    async def check(self) -> None:
        """Wait for the next regular look at batteries and devices."""
        await self.wait(60)

    @property
    def alarms(self) -> list[dict[str, Any]]:
        """Return the alarms in the last report."""
        alarms: list[dict[str, Any]] = requests(self.mock, "PUT", "/alarme")[-1]["alarme"]
        return alarms

    @property
    def descriptions(self) -> list[str]:
        """Return what the last report says is wrong."""
        return sorted(alarm["annotations"]["description"] for alarm in self.alarms)


@pytest.fixture
def house(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory
) -> House:
    """Return a house without any devices."""
    return House(hass, aioclient_mock, freezer)


# Binary sensors


@pytest.mark.parametrize(
    ("device_class", "name", "severity", "german", "english"),
    [
        ("smoke", "HaSmoke", "critical", "Rauch erkannt", "Smoke detected"),
        ("gas", "HaGas", "critical", "Gas erkannt", "Gas detected"),
        (
            "carbon_monoxide",
            "HaCarbonMonoxide",
            "critical",
            "Kohlenmonoxid erkannt",
            "Carbon monoxide detected",
        ),
        ("moisture", "HaMoisture", "critical", "Wasser erkannt", "Water detected"),
        ("safety", "HaSafety", "critical", "Gefahr gemeldet", "Danger reported"),
        ("problem", "HaProblem", "warning", "Problem gemeldet", "Problem reported"),
        ("garage_door", "HaGarageDoor", "warning", "Garagentor offen", "Garage door open"),
        ("running", "HaSensor", "warning", "Sensor meldet Alarm", "Sensor reports an alarm"),
        (None, "HaSensor", "warning", "Sensor meldet Alarm", "Sensor reports an alarm"),
    ],
)
async def test_sensor_alarms(
    hass: HomeAssistant,
    house: House,
    device_class: str | None,
    name: str,
    severity: str,
    german: str,
    english: str,
) -> None:
    """Test severity, name, and title follow the device class, in both languages."""
    entity_id = "binary_sensor.keller"
    attributes = {ATTR_FRIENDLY_NAME: "Melder Keller"}
    if device_class is not None:
        attributes[ATTR_DEVICE_CLASS] = device_class
    house.set(entity_id, STATE_ON, **attributes)
    await house.start(**{CONF_SENSORS: [entity_id]})
    assert house.alarms == [
        {
            "labels": {
                "alertname": name,
                "severity": severity,
                "quelle": "home_assistant",
                "entity_id": entity_id,
            },
            "annotations": {
                "summary": german,
                "description": "Melder Keller",
                "home_assistant": f"{HA_URL}/config/entities?more-info-entity-id={entity_id}",
            },
            "startsAt": "2026-12-22T01:00:00.000Z",
        }
    ]

    await hass.config.async_update(language="en-GB")
    await house.check()
    assert house.alarms[0]["annotations"]["summary"] == english


async def test_sensor_says_where_it_is(house: House) -> None:
    """Test the area and the page of the device are part of the alarm."""
    device_id = house.add_device("Wassermelder", area="Keller")
    entity_id = house.add_entity(device_id, "binary_sensor__moisture", STATE_OFF, house.hub)
    house.set(entity_id, STATE_ON, friendly_name="Wassermelder Feuchtigkeit")
    await house.start(**{CONF_SENSORS: [entity_id]})
    [alarm] = house.alarms
    assert alarm["annotations"]["description"] == "Wassermelder Feuchtigkeit (Keller)"
    assert alarm["annotations"]["home_assistant"] == f"{HA_URL}/config/devices/device/{device_id}"
    assert "device_id" not in alarm["labels"]


async def test_no_link_without_an_address(house: House) -> None:
    """Test the alarm goes out even if Home Assistant does not know its address."""
    house.set("binary_sensor.keller", STATE_ON, friendly_name="Melder")
    with patch("custom_components.vink.helpers.get_url", side_effect=NoURLAvailableError):
        await house.start(**{CONF_SENSORS: ["binary_sensor.keller"]})
    assert house.alarms[0]["annotations"] == {
        "summary": "Sensor meldet Alarm",
        "description": "Melder",
    }


@pytest.mark.parametrize("silent", [STATE_UNKNOWN, STATE_UNAVAILABLE])
async def test_sensor_without_a_value_changes_nothing(house: House, silent: str) -> None:
    """Test a sensor that drops out neither starts nor ends an alarm."""
    house.set("binary_sensor.a", STATE_ON, friendly_name="A")
    house.set("binary_sensor.b", STATE_OFF, friendly_name="B")
    await house.start(**{CONF_SENSORS: ["binary_sensor.a", "binary_sensor.b", "binary_sensor.c"]})
    for entity_id in ("binary_sensor.a", "binary_sensor.b"):
        house.set(entity_id, silent)
    await house.wait(timedelta(minutes=10))
    assert house.descriptions == ["A"]
    house.set("binary_sensor.a", STATE_ON, friendly_name="A")
    await house.wait(2)
    [alarm] = house.alarms
    assert alarm["startsAt"] == "2026-12-22T01:00:00.000Z"


async def test_sensor_delay(house: House, freezer: FrozenDateTimeFactory) -> None:
    """Test a sensor has to be on for a while, and flickering does not count."""
    house.set("binary_sensor.door", STATE_OFF)
    await house.start(
        **{CONF_SENSORS: ["binary_sensor.door", "binary_sensor.gate"], CONF_SENSOR_DELAY: 120}
    )
    for _ in range(4):
        house.set("binary_sensor.door", STATE_ON, friendly_name="Tür")
        await house.wait(100)
        house.set("binary_sensor.door", STATE_OFF)
        await house.wait(5)
    assert house.alarms == []

    house.set("binary_sensor.door", STATE_ON, friendly_name="Tür")
    began = freezer().replace(microsecond=0)
    await house.wait(60)
    house.set("binary_sensor.gate", STATE_ON, friendly_name="Tor")
    await house.wait(56)
    assert house.alarms == []
    await house.wait(3)
    [alarm] = house.alarms
    # It began when the sensor went on, not when the delay was over
    assert alarm["startsAt"].startswith(began.isoformat()[:19])
    await house.wait(60)
    assert house.descriptions == ["Tor", "Tür"]


async def test_sensor_delay_is_exact(
    hass: HomeAssistant, house: House, freezer: FrozenDateTimeFactory
) -> None:
    """Test nobody has to wait for the regular check once the delay is over."""
    house.set("binary_sensor.door", STATE_OFF)
    entry = await house.start(**{CONF_SENSORS: ["binary_sensor.door"], CONF_SENSOR_DELAY: 10})
    house.set("binary_sensor.door", STATE_ON, friendly_name="Tür")
    await advance(hass, freezer, 9)
    await advance(hass, freezer, 0.4)
    assert entry.runtime_data.reporter.async_get_statistics()["alarms_by_source"] == {}
    await advance(hass, freezer, 0.6)
    assert entry.runtime_data.reporter.async_get_statistics()["alarms_by_source"] == {"sensor": 1}
    await advance(hass, freezer, 2)
    assert house.descriptions == ["Tür"]


async def test_alarms_of_vink_are_no_alarms(hass: HomeAssistant, house: House) -> None:
    """Test an alarm cannot keep itself alive through the sensors of Vink."""
    own = er.async_get(hass).async_get_or_create("binary_sensor", DOMAIN, "own")
    house.set(own.entity_id, STATE_ON)
    await house.start(**{CONF_SENSORS: [own.entity_id]})
    assert house.alarms == []


# Batteries


async def test_battery_threshold_with_hysteresis(house: House) -> None:
    """Test a battery is low below the threshold, and fine five points above it."""
    device_id = house.add_device("Bewegungsmelder Flur", sensor__battery="10")
    entity_id = house.entity(device_id, "sensor__battery")
    await house.start(**{CONF_BATTERIES: True})
    assert house.alarms == []

    house.set(entity_id, "9.6")
    await house.check()
    [alarm] = house.alarms
    assert alarm["labels"] == {
        "alertname": "HaBatteryLow",
        "severity": "warning",
        "quelle": "home_assistant",
        "device_id": device_id,
    }
    assert alarm["annotations"] == {
        "summary": "Batterie schwach",
        "description": "Bewegungsmelder Flur 10 %",
        "home_assistant": f"{HA_URL}/config/devices/device/{device_id}",
    }

    for state, description in (
        ("7", "Bewegungsmelder Flur 7 %"),
        ("12", "Bewegungsmelder Flur 12 %"),
        # A device that says nothing keeps the last known level
        (STATE_UNAVAILABLE, "Bewegungsmelder Flur 12 %"),
        (STATE_UNKNOWN, "Bewegungsmelder Flur 12 %"),
        ("leer", "Bewegungsmelder Flur 12 %"),
        ("nan", "Bewegungsmelder Flur 12 %"),
        ("14.9", "Bewegungsmelder Flur 15 %"),
    ):
        house.set(entity_id, state)
        await house.check()
        [current] = house.alarms
        assert current["annotations"]["description"] == description
        assert current["startsAt"] == alarm["startsAt"]

    house.set(entity_id, "15")
    await house.check()
    assert house.alarms == []
    # On its way down it has to go below the threshold again
    house.set(entity_id, "11")
    await house.check()
    assert house.alarms == []


async def test_battery_hysteresis_survives_a_reload(hass: HomeAssistant, house: House) -> None:
    """Test a battery between both limits stays what it was."""
    device_id = house.add_device("Taster", sensor__battery="5")
    house.add_device("Fenster", sensor__battery="12")
    entry = await house.start(**{CONF_BATTERIES: True})
    house.set(house.entity(device_id, "sensor__battery"), "13")
    assert await hass.config_entries.async_reload(entry.entry_id)
    await house.wait(2)
    assert house.descriptions == ["Taster 13 %"]


async def test_one_battery_alarm_per_device(house: House) -> None:
    """Test several batteries of a device share an alarm, which names the lowest."""
    device_id = house.add_device("Kopfhörer", sensor__battery="8", binary_sensor__battery=STATE_OFF)
    second = house.add_entity(device_id, "sensor__battery", "3", house.add_integration("zha", "Z"))
    house.add_device("Türschloss", binary_sensor__battery=STATE_ON, area="Flur")
    await house.start(**{CONF_BATTERIES: True})
    assert house.descriptions == ["Kopfhörer 3 %", "Türschloss (Flur)"]

    house.set(second, "100")
    await house.check()
    assert house.descriptions == ["Kopfhörer 8 %", "Türschloss (Flur)"]
    house.set(house.entity(device_id, "sensor__battery"), "90")
    house.set(house.entity(device_id, "binary_sensor__battery"), STATE_ON)
    await house.check()
    # Only the binary sensor is left, which knows no level
    assert "Kopfhörer 8 %" in house.descriptions
    house.set(house.entity(device_id, "binary_sensor__battery"), STATE_OFF)
    await house.check()
    assert house.descriptions == ["Türschloss (Flur)"]


async def test_batteries_that_do_not_count(hass: HomeAssistant, house: House) -> None:
    """Test phones, excluded and disabled devices, and entities without a device."""
    phones = house.add_integration("mobile_app", "Handy")
    house.add_device("Handy", phones, sensor__battery="1")
    robot = house.add_device("Saugroboter", sensor__battery="1")
    off = house.add_device("Alter Sensor", sensor__battery="1")
    dr.async_get(hass).async_update_device(off, disabled_by=dr.DeviceEntryDisabler.USER)
    hidden = house.add_device("Taster", sensor__battery="1", sensor__power="1")
    er.async_get(hass).async_update_entity(
        house.entity(hidden, "sensor__battery"), disabled_by=er.RegistryEntryDisabler.USER
    )
    house.add_entity(None, "sensor__battery", "1", house.hub)
    house.add_device("Thermostat", sensor__battery="24")
    await house.start(
        **{CONF_BATTERIES: True, CONF_BATTERY_EXCLUDE: [robot], CONF_BATTERY_THRESHOLD: 25}
    )
    assert house.descriptions == ["Thermostat 24 %"]


async def test_removed_device_has_no_battery(hass: HomeAssistant, house: House) -> None:
    """Test the alarm ends together with the device."""
    device_id = house.add_device("Taster", sensor__battery="1")
    await house.start(**{CONF_BATTERIES: True})
    assert len(house.alarms) == 1
    dr.async_get(hass).async_remove_device(device_id)
    await house.check()
    assert house.alarms == []


# Devices


async def test_device_offline(house: House) -> None:
    """Test a device counts as offline once all its entities are away for an hour."""
    device_id = house.add_device("Steckdose", area="Garten", switch="on", sensor__power="4")
    house.add_device("Lampe", light="on")
    await house.start(**{CONF_DEVICES: True})
    house.set(house.entity(device_id, "switch"), STATE_UNAVAILABLE)
    await house.wait(timedelta(minutes=70))
    assert house.alarms == []

    house.set(house.entity(device_id, "sensor__power"), STATE_UNAVAILABLE)
    await house.wait(timedelta(minutes=58))
    assert house.alarms == []
    await house.wait(timedelta(minutes=2))
    [alarm] = house.alarms
    assert alarm["labels"] == {
        "alertname": "HaDeviceOffline",
        "severity": "warning",
        "quelle": "home_assistant",
        "device_id": device_id,
    }
    assert alarm["annotations"] == {
        "summary": "Gerät ohne Verbindung",
        "description": "Steckdose (Garten)",
        "home_assistant": f"{HA_URL}/config/devices/device/{device_id}",
    }
    # Since the last entity was gone
    assert alarm["startsAt"].startswith("2026-12-22T02:10")

    # Not having a value yet says nothing, one real value is enough
    house.set(house.entity(device_id, "switch"), STATE_UNKNOWN)
    await house.check()
    assert len(house.alarms) == 1
    house.set(house.entity(device_id, "switch"), STATE_OFF)
    await house.check()
    assert house.alarms == []


async def test_flapping_device(house: House) -> None:
    """Test a device that comes back now and then is not offline."""
    device_id = house.add_device("Steckdose", switch="on")
    await house.start(**{CONF_DEVICES: True, CONF_DEVICE_MINUTES: 10})
    for _ in range(5):
        house.set(house.entity(device_id, "switch"), STATE_UNAVAILABLE)
        await house.wait(timedelta(minutes=8))
        house.set(house.entity(device_id, "switch"), "on")
        await house.check()
    assert house.alarms == []


async def test_clock_leaps_forward_after_the_start(
    hass: HomeAssistant, house: House, freezer: FrozenDateTimeFactory
) -> None:
    """Test a power failure does not make every device look lost for hours."""
    house.add_device("Steckdose", switch=STATE_UNAVAILABLE)
    hass.set_state(CoreState.not_running)
    entry = make_entry(options={CONF_DEVICES: True})
    await setup_entry(hass, house.mock, entry)
    await finish_start(hass)
    # The time from the network arrives, the devices need a little longer
    freezer.tick(timedelta(hours=5))
    await house.wait(timedelta(minutes=55))
    assert house.alarms == []
    await house.wait(timedelta(minutes=10))
    [alarm] = house.alarms
    assert alarm["startsAt"] > "2026-12-22T06:00"


async def test_devices_that_do_not_count(hass: HomeAssistant, house: House) -> None:
    """Test phones, exceptions, and devices that are just without a value."""
    house.add_device("Handy", house.add_integration("mobile_app", "H"), sensor=STATE_UNAVAILABLE)
    television = house.add_device("Fernseher", media_player=STATE_UNAVAILABLE)
    house.add_device("Taster", event=STATE_UNKNOWN, button=STATE_UNAVAILABLE)
    house.add_device("Ohne Entitäten")
    lost = house.add_device("Ohne Zustand", sensor="1")
    hass.states.async_remove(house.entity(lost, "sensor"))
    # Vink itself is away as well, but who should be told about that
    vink = await house.start(
        **{CONF_DEVICES: True, CONF_DEVICE_MINUTES: 5, CONF_DEVICE_EXCLUDE: [television]}
    )
    for entity in er.async_entries_for_config_entry(er.async_get(hass), vink.entry_id):
        house.set(entity.entity_id, STATE_UNAVAILABLE)
    await house.wait(timedelta(minutes=30))
    assert house.alarms == []


async def test_helpers_do_not_keep_a_device_alive(house: House) -> None:
    """Test an entity of another integration at the device does not hide an outage."""
    device_id = house.add_device("Steckdose", sensor__energy=STATE_UNAVAILABLE)
    house.add_entity(device_id, "sensor", "12", house.add_integration("utility_meter", "Strom"))
    await house.start(**{CONF_DEVICES: True, CONF_DEVICE_MINUTES: 5})
    await house.wait(timedelta(minutes=6))
    assert house.descriptions == ["Steckdose"]


@pytest.mark.parametrize("state", [ConfigEntryState.SETUP_RETRY, ConfigEntryState.SETUP_ERROR])
async def test_failed_integration_is_one_alarm(
    hass: HomeAssistant, house: House, state: ConfigEntryState
) -> None:
    """Test a bridge without power does not raise an alarm for each of its lamps."""
    lamps = [house.add_device(f"Lampe {number}", light="on") for number in range(5)]
    await house.start(**{CONF_DEVICES: True})
    house.set(house.entity(lamps[0], "light"), STATE_UNAVAILABLE)
    await house.wait(timedelta(minutes=61))
    assert house.descriptions == ["Lampe 0"]

    house.hub.mock_state(hass, state)
    for lamp in lamps:
        house.set(house.entity(lamp, "light"), STATE_UNAVAILABLE)
    await house.wait(timedelta(minutes=50))
    # What was wrong before is not over
    assert house.descriptions == ["Lampe 0"]
    # Another attempt does not start the hour again
    house.hub.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
    await house.check()
    house.hub.mock_state(hass, state)
    await house.wait(timedelta(minutes=11))
    assert house.descriptions == ["Lampe 0", "Philips Hue: Hue Bridge"]
    alarm = next(item for item in house.alarms if "config_entry_id" in item["labels"])
    assert alarm["labels"] == {
        "alertname": "HaIntegrationFailed",
        "severity": "warning",
        "quelle": "home_assistant",
        "config_entry_id": house.hub.entry_id,
    }
    assert alarm["annotations"] == {
        "summary": "Integration ausgefallen",
        "description": "Philips Hue: Hue Bridge",
        "home_assistant": (
            f"{HA_URL}/config/integrations/integration/hue#config_entry={house.hub.entry_id}"
        ),
    }

    # The alarm stays during the next attempt, and also if Vink is reloaded then
    house.hub.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
    await house.check()
    [vink] = hass.config_entries.async_entries(DOMAIN)
    assert await hass.config_entries.async_reload(vink.entry_id)
    await house.wait(2)
    assert house.descriptions == ["Lampe 0", "Philips Hue: Hue Bridge"]

    # Back again, but the lamps get the time to answer before they are missed
    house.hub.mock_state(hass, ConfigEntryState.LOADED)
    await house.check()
    assert house.descriptions == ["Lampe 0"]
    for lamp in lamps[:4]:
        house.set(house.entity(lamp, "light"), "on")
    await house.wait(timedelta(minutes=50))
    assert house.alarms == []
    await house.wait(timedelta(minutes=11))
    assert house.descriptions == ["Lampe 4"]


async def test_integration_that_is_being_set_up(hass: HomeAssistant, house: House) -> None:
    """Test a reload of an integration says nothing about its devices."""
    house.add_device("Lampe", light=STATE_UNAVAILABLE)
    await house.start(**{CONF_DEVICES: True, CONF_DEVICE_MINUTES: 5})
    house.hub.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
    await house.wait(timedelta(minutes=10))
    assert house.alarms == []
    house.hub.mock_state(hass, ConfigEntryState.LOADED)
    await house.check()
    assert house.descriptions == ["Lampe"]


async def test_failed_integrations_that_do_not_count(hass: HomeAssistant, house: House) -> None:
    """Test there is no alarm without devices to miss, or for a disabled integration."""
    failed = ConfigEntryState.SETUP_RETRY
    house.add_integration("met", "Wetter", failed)
    printer = house.add_integration("ipp", "Drucker", failed)
    excluded = house.add_device("Drucker", printer, sensor=STATE_UNAVAILABLE)
    house.add_device("Handy", house.add_integration("mobile_app", "Handy", failed), sensor="1")
    sonos = house.add_integration("sonos", "Musik", failed)
    house.add_device("Lautsprecher", sonos, media_player=STATE_UNAVAILABLE)
    await house.start(
        **{CONF_DEVICES: True, CONF_DEVICE_MINUTES: 5, CONF_DEVICE_EXCLUDE: [excluded]}
    )
    await house.wait(timedelta(minutes=6))
    # The name of the integration is there unless the title contains it
    assert house.descriptions == ["Sonos: Musik"]

    sonos.mock_state(hass, ConfigEntryState.NOT_LOADED)
    await hass.config_entries.async_set_disabled_by(sonos.entry_id, ConfigEntryDisabler.USER)
    await house.check()
    assert house.alarms == []


# Repairs


def create_issue(hass: HomeAssistant, issue_id: str, domain: str = "hue", **data: Any) -> None:
    """Create an issue in the list of repairs."""
    ir.async_create_issue(
        hass,
        domain,
        issue_id,
        **{
            "is_fixable": False,
            "severity": ir.IssueSeverity.ERROR,
            "translation_key": issue_id,
            **data,
        },
    )


async def test_repairs(hass: HomeAssistant, house: House) -> None:
    """Test severities, titles in the language of the house, and what is left out."""
    create_issue(
        hass,
        "config_entry_reauth_test",
        "homeassistant",
        translation_key="config_entry_reauth",
        translation_placeholders={"name": "Musik"},
        severity=ir.IssueSeverity.CRITICAL,
    )
    create_issue(
        hass,
        "config_entry_reauth_other",
        "homeassistant",
        issue_domain="sonos",
        translation_key="config_entry_reauth",
        translation_placeholders={"name": "Musik"},
    )
    create_issue(hass, "unknown_text")
    create_issue(hass, "unknown_text", "zha", severity=ir.IssueSeverity.WARNING)
    create_issue(hass, "ignored")
    ir.async_ignore_issue(hass, "hue", "ignored", True)
    # What is wrong with Vink itself cannot be reported to it
    create_issue(hass, "auth_failed", DOMAIN)
    await house.start(**{CONF_REPAIRS: True})

    issues = {alarm["labels"]["issue_id"]: alarm for alarm in house.alarms}
    assert {
        issue_id: (alarm["labels"]["severity"], alarm["annotations"]["description"])
        for issue_id, alarm in issues.items()
    } == {
        "homeassistant.config_entry_reauth_test": (
            "critical",
            "Authentifizierung für Musik abgelaufen",
        ),
        "homeassistant.config_entry_reauth_other": (
            "warning",
            "Sonos: Authentifizierung für Musik abgelaufen",
        ),
        "hue.unknown_text": ("warning", "Philips Hue: unknown_text"),
        "zha.unknown_text": ("info", "Zigbee Home Automation: unknown_text"),
    }
    assert issues["hue.unknown_text"] == {
        "labels": {
            "alertname": "HaRepair",
            "severity": "warning",
            "quelle": "home_assistant",
            "issue_id": "hue.unknown_text",
        },
        "annotations": {
            "summary": "Reparatur nötig",
            "description": "Philips Hue: unknown_text",
            "home_assistant": f"{HA_URL}/config/repairs",
        },
        "startsAt": "2026-12-22T01:00:00.000Z",
    }

    # Changes are noticed right away
    ir.async_ignore_issue(hass, "hue", "ignored", False)
    ir.async_delete_issue(hass, "zha", "unknown_text")
    await house.wait(2)
    assert {alarm["labels"]["issue_id"] for alarm in house.alarms} == {
        "homeassistant.config_entry_reauth_test",
        "homeassistant.config_entry_reauth_other",
        "hue.unknown_text",
        "hue.ignored",
    }


async def test_repairs_that_take_a_while_after_a_restart(
    hass: HomeAssistant, house: House, issue_registry: ir.IssueRegistry
) -> None:
    """Test an issue only ends if somebody says so, or if nobody does for an hour."""
    for issue_id in ("back", "deleted", "silent", "ignored"):
        create_issue(hass, issue_id)
    entry = await house.start(**{CONF_REPAIRS: True})
    before = house.alarms
    assert len(before) == 4

    # Home Assistant only remembers that these issues were there
    for key, issue in issue_registry.issues.items():
        issue_registry.issues[key] = replace(issue, active=False)
    await restart(hass, entry)
    await house.wait(timedelta(minutes=10))
    assert house.alarms == before

    create_issue(hass, "back")
    ir.async_delete_issue(hass, "hue", "deleted")
    ir.async_ignore_issue(hass, "hue", "ignored", True)
    await house.wait(2)
    assert house.descriptions == ["Philips Hue: back", "Philips Hue: silent"]
    assert house.alarms == [alarm for alarm in before if alarm in house.alarms]
    await house.wait(timedelta(minutes=54))
    assert house.descriptions == ["Philips Hue: back"]


async def test_repairs_of_a_disabled_integration(hass: HomeAssistant, house: House) -> None:
    """Test an issue that is hidden in the list of repairs is no alarm."""
    create_issue(hass, "problem", config_entry_id=house.hub.entry_id)
    await house.start(**{CONF_REPAIRS: True})
    assert len(house.alarms) == 1
    house.hub.mock_state(hass, ConfigEntryState.NOT_LOADED)
    await hass.config_entries.async_set_disabled_by(house.hub.entry_id, ConfigEntryDisabler.USER)
    await house.check()
    assert house.alarms == []
