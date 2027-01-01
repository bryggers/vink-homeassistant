"""Bring alarms to a phone through Home Assistant when Vink cannot do it.

That is the case if Vink reaches no phone, then it calls a webhook. It is also the
case if Home Assistant does not reach Vink, see the reporter.
"""

import asyncio
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from functools import partial
from http import HTTPStatus
import logging
from typing import Any

from aiohttp import web
from aiohttp.hdrs import METH_POST
import probatio as vol

from homeassistant.components import webhook
from homeassistant.components.notify import (
    DOMAIN as NOTIFY_DOMAIN,
    NotifyService,
    NotifyServiceArgument,
)
from homeassistant.const import ATTR_ENTITY_ID, CONF_WEBHOOK_ID, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, callback
from homeassistant.util.json import json_loads

from .const import (
    ALERTMANAGER_VERSION,
    ANNOTATION_DESCRIPTION,
    ANNOTATION_SUMMARY,
    CONF_NOTIFY_ENTITIES,
    DOMAIN,
    LABEL_NAME,
    LABEL_SEVERITY,
    MANUFACTURER,
    MAX_NOTIFICATION_LINES,
    MAX_WEBHOOK_BYTES,
    PROBE_NAME,
)
from .data import VinkConfigEntry
from .texts import Texts, get_texts

_LOGGER = logging.getLogger(__name__)

_READ_BYTES = 64 * 1024
_FIRING = "firing"
_RESOLVED = "resolved"

_STRINGS = vol.Schema({str: str})
_STATUS = vol.In([_FIRING, _RESOLVED])

# What this integration uses of the webhook format of Alertmanager, version 4
PAYLOAD_SCHEMA = vol.Schema(
    {
        vol.Required("version"): ALERTMANAGER_VERSION,
        vol.Required("status"): _STATUS,
        vol.Optional("truncatedAlerts", default=0): vol.All(int, vol.Range(min=0)),
        vol.Optional("commonLabels", default=dict): _STRINGS,
        vol.Optional("commonAnnotations", default=dict): _STRINGS,
        vol.Required("alerts"): vol.All(
            [
                vol.Schema(
                    {
                        vol.Required("status"): _STATUS,
                        vol.Required("labels"): _STRINGS,
                        vol.Optional("annotations", default=dict): _STRINGS,
                    },
                    extra=vol.ALLOW_EXTRA,
                )
            ],
            vol.Length(min=1),
        ),
    },
    extra=vol.ALLOW_EXTRA,
)


def _line(labels: Mapping[str, str], annotations: Mapping[str, str]) -> str:
    """Return one alarm as one line: its description, or else its labels."""
    if description := " ".join(annotations.get(ANNOTATION_DESCRIPTION, "").split()):
        return description
    details = [
        f"{label}={value}"
        for label, value in labels.items()
        if label not in (LABEL_NAME, LABEL_SEVERITY)
    ]
    return ", ".join(details) or labels.get(LABEL_NAME, MANUFACTURER)


def compose_message(
    texts: Texts,
    alarms: Iterable[tuple[Mapping[str, str], Mapping[str, str]]],
    *,
    left_out: int = 0,
) -> str:
    """Return a few lines about alarms, given as labels and annotations."""
    lines = list(dict.fromkeys(_line(labels, annotations) for labels, annotations in alarms))
    left_out += len(lines[MAX_NOTIFICATION_LINES:])
    lines = lines[:MAX_NOTIFICATION_LINES]
    if left_out:
        lines.append(texts.more.format(count=left_out))
    return "\n".join(lines)


def compose_notification(texts: Texts, payload: Mapping[str, Any]) -> tuple[str, str]:
    """Return title and message for a payload of Alertmanager."""
    status = payload["status"]
    alerts = [alert for alert in payload["alerts"] if alert["status"] == status]
    # The status of the payload always fits at least one alarm, but better safe than silent
    alerts = alerts or payload["alerts"]
    severity = payload["commonLabels"].get(LABEL_SEVERITY)
    if severity in texts.severities and all(
        alert["labels"].keys() <= {LABEL_SEVERITY} and not alert["annotations"] for alert in alerts
    ):
        title = texts.severities[severity]
        if status == _RESOLVED:
            title = texts.resolved.format(title=title)
        return title, texts.open_vink
    title = (
        payload["commonAnnotations"].get(ANNOTATION_SUMMARY)
        or payload["commonLabels"].get(LABEL_NAME)
        or alerts[0]["labels"].get(LABEL_NAME, MANUFACTURER)
    )
    if status == _RESOLVED:
        title = texts.resolved.format(title=title)
    message = compose_message(
        texts,
        ((alert["labels"], alert["annotations"]) for alert in alerts),
        left_out=payload["truncatedAlerts"],
    )
    return title, message


async def _async_notify_one(hass: HomeAssistant, entity_id: str, title: str, message: str) -> bool:
    """Send a notification to one entity, return whether that worked."""
    state = hass.states.get(entity_id)
    if state is None or state.state == STATE_UNAVAILABLE:
        _LOGGER.warning("%s cannot take a notification right now", entity_id)
        return False
    try:
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {NotifyServiceArgument.TITLE: title, NotifyServiceArgument.MESSAGE: message},
            blocking=True,
            target={ATTR_ENTITY_ID: entity_id},
        )
    except Exception as err:
        # Whatever is wrong with one phone, the others have to ring
        _LOGGER.warning("%s did not take a notification: %s", entity_id, err)
        return False
    return True


async def async_notify(
    hass: HomeAssistant, entity_ids: Sequence[str], title: str, message: str
) -> bool:
    """Send a notification to all entities, return whether any of them took it."""
    return any(
        await asyncio.gather(
            *(_async_notify_one(hass, entity_id, title, message) for entity_id in entity_ids)
        )
    )


async def _async_read_payload(request: web.Request) -> dict[str, Any] | None:
    """Return the payload of a request, or None if it is too long or something else."""
    body = b""
    while chunk := await request.content.read(_READ_BYTES):
        body += chunk
        if len(body) > MAX_WEBHOOK_BYTES:
            return None
    try:
        payload: dict[str, Any] = PAYLOAD_SCHEMA(json_loads(body))
    except (ValueError, vol.Invalid) as err:
        _LOGGER.debug("Ignoring a request that is not from Alertmanager: %s", type(err).__name__)
        return None
    return payload


async def _async_handle_webhook(
    entry: VinkConfigEntry | None, hass: HomeAssistant, _webhook_id: str, request: web.Request
) -> web.Response:
    """Turn an alarm from Vink into a notification."""
    if (payload := await _async_read_payload(request)) is None:
        return web.Response(status=HTTPStatus.BAD_REQUEST)
    if payload["commonLabels"].get(LABEL_NAME) == PROBE_NAME:
        return web.Response(status=HTTPStatus.OK)
    if entry is not None and not entry.runtime_data.coordinator.allows("ersatzweg"):
        return web.Response(status=HTTPStatus.FORBIDDEN)
    entity_ids = entry.options.get(CONF_NOTIFY_ENTITIES, []) if entry is not None else []
    if await async_notify(hass, entity_ids, *compose_notification(get_texts(hass), payload)):
        return web.Response(status=HTTPStatus.OK)
    # Vink must not think that somebody knows about the alarm now
    return web.Response(status=HTTPStatus.SERVICE_UNAVAILABLE)


@callback
def _async_register_webhook(
    hass: HomeAssistant, webhook_id: str, entry: VinkConfigEntry | None = None
) -> None:
    """Listen for alarms from Vink, which only become notifications with an entry."""
    webhook.async_register(
        hass,
        DOMAIN,
        entry.title if entry is not None else MANUFACTURER,
        webhook_id,
        partial(_async_handle_webhook, entry),
        local_only=False,
        allowed_methods=[METH_POST],
    )


@callback
def async_register_fallback(hass: HomeAssistant, entry: VinkConfigEntry) -> None:
    """Listen for alarms Vink could not bring to a phone, if that has been set up."""
    if (webhook_id := entry.data.get(CONF_WEBHOOK_ID)) is None:
        return
    _async_register_webhook(hass, webhook_id, entry)
    entry.async_on_unload(partial(webhook.async_unregister, hass, webhook_id))


@contextmanager
def answer_probe(hass: HomeAssistant, webhook_id: str) -> Iterator[None]:
    """Listen for the probe Vink sends as soon as it gets to know the webhook."""
    try:
        _async_register_webhook(hass, webhook_id)
    except ValueError:
        # The entry is loaded and already listens to this webhook
        yield
        return
    try:
        yield
    finally:
        webhook.async_unregister(hass, webhook_id)
