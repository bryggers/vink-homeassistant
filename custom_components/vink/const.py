"""Constants for the Vink integration."""

from datetime import timedelta
from typing import Final

from homeassistant.const import Platform

DOMAIN: Final = "vink"
MANUFACTURER: Final = "Vink"

# Value of "app" in GET /api/v1/info that identifies a Vink server
APP_VINK: Final = "vink"
# Scope ("bereich") an API key needs for everything this integration does
SCOPE_HOUSEHOLD: Final = "haushalt"

# Sensors first: Home Assistant writes the states in this order. An automation that
# starts with a binary sensor then finds the matching list, not the one from before.
PLATFORMS: Final[list[Platform]] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.EVENT,
    Platform.SWITCH,
]

# Shown in the forms, because translations must not contain addresses
EXAMPLE_URL: Final = "https://vink.example.net"

# Config entry data besides CONF_URL, CONF_API_KEY, and CONF_WEBHOOK_ID
CONF_HOME_ASSISTANT_URL: Final = "home_assistant_url"

# Fields of the "connect" step, the notify entities are kept as an option
CONF_FALLBACK: Final = "fallback"
CONF_NOTIFY_ENTITIES: Final = "notify_entities"
CONF_REPLACE_FALLBACK: Final = "replace_fallback"
CONF_CONNECT_PLEJE: Final = "connect_pleje"
CONF_PLEJE_ENTRY: Final = "pleje_entry"
CONF_PLEJE_REPORTS: Final = "pleje_reports"
CONF_REPLACE_PLEJE: Final = "replace_pleje"

# Options: general settings
CONF_MAINTENANCE_MINUTES: Final = "maintenance_minutes"
CONF_RECORD_DETAILS: Final = "record_details"
CONF_PERMISSIONS: Final = "permissions"
CONF_POLLING_INTERVAL: Final = "polling_interval"

DEFAULT_MAINTENANCE_MINUTES: Final = 60
DEFAULT_POLLING_INTERVAL: Final = 300
MIN_POLLING_INTERVAL: Final = 30
MAX_POLLING_INTERVAL: Final = 3600

# Options: what Home Assistant reports on its own
CONF_SENSORS: Final = "sensors"
CONF_SENSOR_DELAY: Final = "sensor_delay"
CONF_BATTERIES: Final = "batteries"
CONF_BATTERY_THRESHOLD: Final = "battery_threshold"
CONF_BATTERY_EXCLUDE: Final = "battery_exclude"
CONF_DEVICES: Final = "devices"
CONF_DEVICE_MINUTES: Final = "device_minutes"
CONF_DEVICE_EXCLUDE: Final = "device_exclude"
CONF_REPAIRS: Final = "repairs"

DEFAULT_SENSOR_DELAY: Final = 0
DEFAULT_BATTERY_THRESHOLD: Final = 10
DEFAULT_DEVICE_MINUTES: Final = 60
MAX_SENSOR_DELAY: Final = 3600
MIN_BATTERY_THRESHOLD: Final = 1
MAX_BATTERY_THRESHOLD: Final = 50
MIN_DEVICE_MINUTES: Final = 5
MAX_DEVICE_MINUTES: Final = 10080
# Points above the threshold at which a battery counts as fine again
BATTERY_HYSTERESIS: Final = 5

# Polling & SSE backoff settings
SSE_HEARTBEAT_TIMEOUT: Final = 60.0
SSE_RECONNECT_BASE_DELAY: Final = 2.0
SSE_RECONNECT_MAX_DELAY: Final = 60.0
SSE_REFRESH_COOLDOWN: Final = 0.5
# The stream announces changed alarms, but the upstream source can also fall silent.
POLLING_WHEN_SSE_CONNECTED: Final = timedelta(minutes=5)
API_TIMEOUT_SECONDS: Final = 15.0
# Vink calls the other app back before it answers, so give it more time
CONNECT_TIMEOUT_SECONDS: Final = 45.0
UNREACHABLE_REPAIR_THRESHOLD: Final = 3

# Reporting: alarms are sent shortly after a change, and all of them regularly
REPORT_DELAY: Final = timedelta(seconds=2)
REPORT_RETRY_DELAY: Final = timedelta(seconds=30)
REPORT_INTERVAL: Final = timedelta(minutes=5)
# How often batteries, devices, and integrations are looked at
CHECK_INTERVAL: Final = timedelta(minutes=1)
# Entities need this long after a start of Home Assistant to have real states
STARTUP_GRACE: Final = timedelta(minutes=3)
# Integrations may take longer than that to find out that something is still wrong
REPAIR_GRACE: Final = timedelta(hours=1)
# When an urgent alarm that Vink did not take goes to a phone without it
FALLBACK_DELAY: Final = timedelta(seconds=60)
MAX_REPORTED_ALARMS: Final = 500
# How long an unload waits for a report on its way, Home Assistant gives it ten seconds
REPORT_STOP_TIMEOUT: Final = 8.0

STORAGE_VERSION: Final = 1
STORAGE_SAVE_DELAY: Final = 1.0

# The fallback: alarms in the format of Alertmanager become one notification
MAX_WEBHOOK_BYTES: Final = 256 * 1024
ALERTMANAGER_VERSION: Final = "4"
# Alarm with which Vink tries out the webhook, nobody has to know about it
PROBE_NAME: Final = "VinkProbe"
MAX_NOTIFICATION_LINES: Final = 6

# Longest list of alarms in a state attribute
MAX_LISTED_ALARMS: Final = 10

# Apps Vink can be connected to through /api/v1/verbund
APP_HOME_ASSISTANT: Final = "home_assistant"
APP_PLEJE: Final = "pleje"
PLEJE_DOMAIN: Final = "pleje"
MOBILE_APP_DOMAIN: Final = "mobile_app"

# Home Assistant bus event name
EVENT_VINK: Final = "vink_event"
PUBLIC_EVENT_FIELDS: Final = frozenset({"art", "schwere", "feuernd", "behoben", "alarm_ids"})

# Severities ("schwere", label "severity"), the worst one first
SEVERITY_CRITICAL: Final = "critical"
SEVERITY_WARNING: Final = "warning"
SEVERITY_INFO: Final = "info"
SEVERITIES: Final[tuple[str, ...]] = (SEVERITY_CRITICAL, SEVERITY_WARNING, SEVERITY_INFO)
# Nobody has to be woken up without Vink for anything else
URGENT_SEVERITIES: Final[frozenset[str]] = frozenset({SEVERITY_CRITICAL, SEVERITY_WARNING})

# Labels of an alarm, together they identify it
LABEL_NAME: Final = "alertname"
LABEL_SEVERITY: Final = "severity"
LABEL_SOURCE: Final = "quelle"
LABEL_ALARM_ID: Final = "alarm_id"
LABEL_CONFIG_ENTRY_ID: Final = "config_entry_id"
LABEL_DEVICE_ID: Final = "device_id"
LABEL_ENTITY_ID: Final = "entity_id"
LABEL_ISSUE_ID: Final = "issue_id"
SOURCE_HOME_ASSISTANT: Final = "home_assistant"

# Annotations of an alarm, everything that may change
ANNOTATION_SUMMARY: Final = "summary"
ANNOTATION_DESCRIPTION: Final = "description"
ANNOTATION_HOME_ASSISTANT: Final = "home_assistant"
ANNOTATION_LINK: Final = "link"

# Names of the alarms Home Assistant reports on its own
ALARM_BATTERY_LOW: Final = "HaBatteryLow"
ALARM_DEVICE_OFFLINE: Final = "HaDeviceOffline"
ALARM_INTEGRATION_FAILED: Final = "HaIntegrationFailed"
ALARM_REPAIR: Final = "HaRepair"
ALARM_SENSOR: Final = "HaSensor"
ALARM_PREFIX: Final = "Ha"

# Vink SSE event types
SSE_EVENT_ALARMS: Final = "alarme"
SSE_EVENT_NOTIFICATION: Final = "mitteilung"
# Kind ("art") of a notification that says an alarm is over
KIND_RESOLVED: Final = "entwarnung"

# Types of the event entity, besides the severities
EVENT_TYPE_RESOLVED: Final = "resolved"
EVENT_TYPES: Final[tuple[str, ...]] = (*SEVERITIES, EVENT_TYPE_RESOLVED)

# Service / action names
SERVICE_REPORT_ALARM: Final = "report_alarm"
SERVICE_RESOLVE_ALARM: Final = "resolve_alarm"
SERVICE_SILENCE_ALARM: Final = "silence_alarm"
SERVICE_REMOVE_SILENCE: Final = "remove_silence"
SERVICE_START_MAINTENANCE: Final = "start_maintenance"
SERVICE_END_MAINTENANCE: Final = "end_maintenance"
SERVICE_GET_ALARMS: Final = "get_alarms"

# Service field names
ATTR_ENTRY_ID: Final = "entry_id"
ATTR_ALARM_ID: Final = "alarm_id"
ATTR_NAME: Final = "name"
ATTR_TITLE: Final = "title"
ATTR_MESSAGE: Final = "message"
ATTR_SEVERITY: Final = "severity"
ATTR_LINK: Final = "link"
ATTR_DEVICE_ID: Final = "device_id"
ATTR_ENTITY_ID: Final = "entity_id"
ATTR_EXPIRES_HOURS: Final = "expires_hours"
ATTR_DURATION: Final = "duration"
ATTR_SCOPE: Final = "scope"
ATTR_SILENCE_ID: Final = "silence_id"
ATTR_REASON: Final = "reason"
ATTR_INCLUDE_CRITICAL: Final = "include_critical"
ATTR_STATE: Final = "state"
ATTR_DAYS: Final = "days"

# Values of the fields "scope" and "state", and what Vink calls them
SCOPES: Final[dict[str, str]] = {"this": "dieser", "all": "alle"}
STATES: Final[dict[str, str]] = {"firing": "feuert", "all": "alle"}

MAX_EXPIRES_HOURS: Final = 8760
DEFAULT_SILENCE: Final = timedelta(hours=1)
DEFAULT_DAYS: Final = 7
MAX_DAYS: Final = 365
# Longest silence and longest maintenance Vink accepts
MAX_SILENCE: Final = timedelta(days=30)
MAX_MAINTENANCE: Final = timedelta(days=7)

# Assist intents
INTENT_STATUS: Final = "VinkStatus"
INTENT_ACTIVE_ALARMS: Final = "VinkActiveAlarms"
INTENT_START_MAINTENANCE: Final = "VinkStartMaintenance"
INTENT_END_MAINTENANCE: Final = "VinkEndMaintenance"

# Repair issue prefixes
REPAIR_AUTH_FAILED_PREFIX: Final = "auth_failed_"
REPAIR_UNREACHABLE_PREFIX: Final = "unreachable_"
