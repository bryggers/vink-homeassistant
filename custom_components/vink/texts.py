"""Texts of the alarms and notifications Home Assistant writes itself.

They are in the language of the Home Assistant installation, because nobody in
particular reads them. German and English are supported.
"""

from dataclasses import dataclass

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.core import HomeAssistant, callback


@dataclass(frozen=True, slots=True)
class Texts:
    """All texts in one language."""

    battery_low: str
    battery_level: str
    device_offline: str
    integration_failed: str
    repair: str
    # Per device class of a binary sensor, what it means when it is on
    sensors: dict[str, str]
    sensor: str
    severities: dict[str, str]
    open_vink: str
    resolved: str
    more: str


_GERMAN = Texts(
    battery_low="Batterie schwach",
    battery_level="{name} {level} %",
    device_offline="Gerät ohne Verbindung",
    integration_failed="Integration ausgefallen",
    repair="Reparatur nötig",
    sensors={
        BinarySensorDeviceClass.BATTERY: "Batterie schwach",
        BinarySensorDeviceClass.CO: "Kohlenmonoxid erkannt",
        BinarySensorDeviceClass.COLD: "Zu kalt",
        BinarySensorDeviceClass.DOOR: "Tür offen",
        BinarySensorDeviceClass.GARAGE_DOOR: "Garagentor offen",
        BinarySensorDeviceClass.GAS: "Gas erkannt",
        BinarySensorDeviceClass.GLASS_BREAK: "Glasbruch erkannt",
        BinarySensorDeviceClass.HEAT: "Zu heiß",
        BinarySensorDeviceClass.LOCK: "Nicht verriegelt",
        BinarySensorDeviceClass.MOISTURE: "Wasser erkannt",
        BinarySensorDeviceClass.MOTION: "Bewegung erkannt",
        BinarySensorDeviceClass.OPENING: "Offen",
        BinarySensorDeviceClass.PROBLEM: "Problem gemeldet",
        BinarySensorDeviceClass.SAFETY: "Gefahr gemeldet",
        BinarySensorDeviceClass.SMOKE: "Rauch erkannt",
        BinarySensorDeviceClass.SOUND: "Geräusch erkannt",
        BinarySensorDeviceClass.TAMPER: "Manipulation erkannt",
        BinarySensorDeviceClass.VIBRATION: "Erschütterung erkannt",
        BinarySensorDeviceClass.WINDOW: "Fenster offen",
    },
    sensor="Sensor meldet Alarm",
    severities={"critical": "Kritischer Alarm", "warning": "Warnung", "info": "Hinweis"},
    open_vink="Öffne Vink für Einzelheiten.",
    resolved="Behoben: {title}",
    more="und {count} weitere",
)
_ENGLISH = Texts(
    battery_low="Battery low",
    battery_level="{name} {level}%",
    device_offline="Device offline",
    integration_failed="Integration failed",
    repair="Repair needed",
    sensors={
        BinarySensorDeviceClass.BATTERY: "Battery low",
        BinarySensorDeviceClass.CO: "Carbon monoxide detected",
        BinarySensorDeviceClass.COLD: "Too cold",
        BinarySensorDeviceClass.DOOR: "Door open",
        BinarySensorDeviceClass.GARAGE_DOOR: "Garage door open",
        BinarySensorDeviceClass.GAS: "Gas detected",
        BinarySensorDeviceClass.GLASS_BREAK: "Glass break detected",
        BinarySensorDeviceClass.HEAT: "Too hot",
        BinarySensorDeviceClass.LOCK: "Not locked",
        BinarySensorDeviceClass.MOISTURE: "Water detected",
        BinarySensorDeviceClass.MOTION: "Motion detected",
        BinarySensorDeviceClass.OPENING: "Open",
        BinarySensorDeviceClass.PROBLEM: "Problem reported",
        BinarySensorDeviceClass.SAFETY: "Danger reported",
        BinarySensorDeviceClass.SMOKE: "Smoke detected",
        BinarySensorDeviceClass.SOUND: "Sound detected",
        BinarySensorDeviceClass.TAMPER: "Tampering detected",
        BinarySensorDeviceClass.VIBRATION: "Vibration detected",
        BinarySensorDeviceClass.WINDOW: "Window open",
    },
    sensor="Sensor reports an alarm",
    severities={"critical": "Critical alarm", "warning": "Warning", "info": "Information"},
    open_vink="Open Vink for details.",
    resolved="Resolved: {title}",
    more="and {count} more",
)


def is_german(language: str) -> bool:
    """Return whether a language is some kind of German."""
    return language.lower().startswith("de")


@callback
def get_texts(hass: HomeAssistant) -> Texts:
    """Return the texts in German or, for every other language, in English."""
    return _GERMAN if is_german(hass.config.language) else _ENGLISH
