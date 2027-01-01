"""Tests for the webhook through which Vink reaches a phone with Home Assistant."""

from typing import Any

from aiohttp.test_utils import TestClient
import pytest
from pytest_homeassistant.common import async_mock_service
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.vink.const import CONF_NOTIFY_ENTITIES
from custom_components.vink.fallback import answer_probe
from homeassistant.const import ATTR_ENTITY_ID, CONF_WEBHOOK_ID, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component

from .conftest import (
    INFO_PAYLOAD,
    PHONE,
    WEBHOOK_ID,
    make_entry,
    mock_standard_endpoints,
    setup_entry,
)

PATH = f"/api/webhook/{WEBHOOK_ID}"
OTHER_PHONE = "notify.tablet"

pytestmark = pytest.mark.usefixtures("disable_sse")


def alert(description: str | None = None, status: str = "firing", **labels: str) -> dict[str, Any]:
    """Return one alarm the way Alertmanager describes it."""
    return {
        "status": status,
        "labels": {"alertname": "BatterieSchwach", "severity": "warning", **labels},
        "annotations": {
            "summary": "Batterien schwach",
            **({"description": description} if description is not None else {}),
        },
        "startsAt": "2026-12-22T01:00:00Z",
        "endsAt": "0001-01-01T00:00:00Z",
        "generatorURL": "",
        "fingerprint": "0123456789abcdef",
    }


def payload(*alerts: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """Return a payload of the webhook format, version 4."""
    return {
        "version": "4",
        "groupKey": '{}:{alertname="BatterieSchwach"}',
        "truncatedAlerts": 0,
        "status": "firing",
        "receiver": "vink",
        "groupLabels": {"alertname": "BatterieSchwach"},
        "commonLabels": {"alertname": "BatterieSchwach", "severity": "warning"},
        "commonAnnotations": {"summary": "Batterien schwach"},
        "externalURL": "",
        "alerts": list(alerts),
        **changes,
    }


@pytest.fixture
def phones(hass: HomeAssistant) -> list[ServiceCall]:
    """Return what is sent to the phones."""
    for entity_id in (PHONE, OTHER_PHONE):
        hass.states.async_set(entity_id, STATE_UNKNOWN)
    calls: list[ServiceCall] = async_mock_service(hass, "notify", "send_message")
    return calls


@pytest.fixture
async def client(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth: ClientSessionGenerator,
    disable_sse: None,
) -> TestClient[Any, Any]:
    """Set up Vink with the fallback, and return a client without any rights."""
    await hass.config.async_update(language="de")
    assert await async_setup_component(hass, "webhook", {})
    entry = make_entry(
        data={CONF_WEBHOOK_ID: WEBHOOK_ID}, options={CONF_NOTIFY_ENTITIES: [PHONE, OTHER_PHONE]}
    )
    await setup_entry(hass, aioclient_mock, entry)
    test_client: TestClient[Any, Any] = await hass_client_no_auth()
    return test_client


@pytest.mark.parametrize(
    ("data", "title", "message"),
    [
        (
            payload(alert("Taster Flur 1 %")),
            "Batterien schwach",
            "Taster Flur 1 %",
        ),
        (
            # The same line twice, an old one, line breaks, and one without a text
            payload(
                alert("Taster Flur 1 %", device="a"),
                alert("Taster Flur 1 %", device="b"),
                alert("Fenster  Bad\n0 %"),
                alert("Längst wieder gut", "resolved"),
                alert(None, instance="server", job="node"),
                alert(None),
            ),
            "Batterien schwach",
            "Taster Flur 1 %\nFenster Bad 0 %\ninstance=server, job=node\nBatterieSchwach",
        ),
        (
            payload(*(alert(f"Gerät {number}") for number in range(1, 10)), truncatedAlerts=3),
            "Batterien schwach",
            "Gerät 1\nGerät 2\nGerät 3\nGerät 4\nGerät 5\nGerät 6\nund 6 weitere",
        ),
        (
            payload(alert("Taster Flur 100 %", "resolved"), status="resolved"),
            "Behoben: Batterien schwach",
            "Taster Flur 100 %",
        ),
        (
            payload(alert("Taster Flur"), commonAnnotations={}),
            "BatterieSchwach",
            "Taster Flur",
        ),
        (
            # Only what is necessary, and a status that fits no alarm
            {
                "version": "4",
                "status": "firing",
                "alerts": [{"status": "resolved", "labels": {}}],
            },
            "Vink",
            "Vink",
        ),
    ],
)
async def test_alarm_becomes_a_notification(
    client: TestClient[Any, Any],
    phones: list[ServiceCall],
    data: dict[str, Any],
    title: str,
    message: str,
) -> None:
    """Test title and text, on every phone that was chosen."""
    response = await client.post(PATH, json=data)
    assert response.status == 200
    assert [call.data for call in phones] == [
        {ATTR_ENTITY_ID: entity_id, "title": title, "message": message}
        for entity_id in (PHONE, OTHER_PHONE)
    ]


async def test_notification_in_english(
    hass: HomeAssistant, client: TestClient[Any, Any], phones: list[ServiceCall]
) -> None:
    """Test every other language gets English texts."""
    await hass.config.async_update(language="nl")
    alerts = [alert(f"Device {number}", "resolved") for number in range(8)]
    await client.post(PATH, json=payload(*alerts, status="resolved"))
    assert phones[0].data["title"] == "Resolved: Batterien schwach"
    assert phones[0].data["message"].endswith("\nand 2 more")


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not json",
        b"[]",
        b"{}",
        b'{"version": "4", "status": "firing", "alerts": []}',
        b'{"version": "1", "status": "firing", "alerts": [{"status": "firing", "labels": {}}]}',
        b'{"version": "4", "status": "odd", "alerts": [{"status": "firing", "labels": {}}]}',
        b'{"version": "4", "status": "firing", "alerts": [{"status": "firing", "labels": {"a": 1}}]}',
        b'{"version": "4", "status": "firing", "alerts": ["firing"]}',
        b" " * (256 * 1024 + 1),
    ],
)
async def test_everything_else_is_refused(
    client: TestClient[Any, Any],
    phones: list[ServiceCall],
    caplog: pytest.LogCaptureFixture,
    body: bytes,
) -> None:
    """Test a body that is too long or has another form does not reach a phone."""
    response = await client.post(PATH, data=body)
    assert response.status == 400
    assert phones == []
    assert "Error processing webhook" not in caplog.text


async def test_largest_body(client: TestClient[Any, Any], phones: list[ServiceCall]) -> None:
    """Test a body just below the limit is read completely."""
    data = payload(alert("x" * 250_000))
    response = await client.post(PATH, json=data)
    assert response.status == 200
    assert len(phones[0].data["message"]) == 250_000


async def test_only_post_is_allowed(
    client: TestClient[Any, Any], phones: list[ServiceCall]
) -> None:
    """Test a browser that opens the address does nothing."""
    assert (await client.get(PATH)).status == 405
    assert (await client.put(PATH, json=payload(alert("x")))).status == 405
    assert phones == []


async def test_probe_bothers_nobody(
    client: TestClient[Any, Any], phones: list[ServiceCall]
) -> None:
    """Test Vink can try out the webhook without a phone ringing."""
    probe = payload(alert("Probe"), commonLabels={"alertname": "VinkProbe", "severity": "info"})
    assert (await client.post(PATH, json=probe)).status == 200
    assert phones == []


async def test_vink_learns_that_no_phone_was_reached(
    hass: HomeAssistant,
    client: TestClient[Any, Any],
    phones: list[ServiceCall],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an error is reported back, but not as long as one phone works."""
    hass.states.async_set(PHONE, STATE_UNAVAILABLE)
    assert (await client.post(PATH, json=payload(alert("x")))).status == 200
    assert [call.data[ATTR_ENTITY_ID] for call in phones] == [OTHER_PHONE]

    async_mock_service(
        hass, "notify", "send_message", raise_exception=HomeAssistantError("No push token")
    )
    assert (await client.post(PATH, json=payload(alert("x")))).status == 503
    assert f"{OTHER_PHONE} did not take a notification: No push token" in caplog.text
    assert WEBHOOK_ID not in "".join(
        record.getMessage() for record in caplog.records if "vink" in record.name
    )


async def test_webhook_ends_with_the_entry(
    hass: HomeAssistant, client: TestClient[Any, Any], phones: list[ServiceCall]
) -> None:
    """Test nobody listens anymore once the entry is unloaded."""
    [entry] = hass.config_entries.async_entries("vink")
    assert await hass.config_entries.async_unload(entry.entry_id)
    # Home Assistant does not give away whether a webhook exists
    assert (await client.post(PATH, json=payload(alert("x")))).status == 200
    assert phones == []


async def test_answering_the_probe_before_there_is_an_entry(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    phones: list[ServiceCall],
) -> None:
    """Test the webhook answers while Vink is being told about it, but only the probe."""
    assert await async_setup_component(hass, "webhook", {})
    client = await hass_client_no_auth()
    probe = payload(alert("Probe"), commonLabels={"alertname": "VinkProbe"})
    with answer_probe(hass, WEBHOOK_ID):
        assert (await client.post(PATH, json=probe)).status == 200
        assert (await client.post(PATH, json=payload(alert("x")))).status == 503
        # The loaded entry of the options flow already listens
        with answer_probe(hass, WEBHOOK_ID):
            pass
        assert (await client.post(PATH, json=payload(alert("x")))).status == 503
    assert (await client.post(PATH, json=payload(alert("x")))).status == 200
    assert phones == []


@pytest.mark.parametrize(
    ("status", "title"), [("firing", "Kritischer Alarm"), ("resolved", "Behoben: Kritischer Alarm")]
)
async def test_anonymous_notification_keeps_severity(
    client: TestClient[Any, Any],
    phones: list[ServiceCall],
    status: str,
    title: str,
) -> None:
    data = {
        "version": "4",
        "status": status,
        "commonLabels": {"severity": "critical"},
        "commonAnnotations": {},
        "groupLabels": {},
        "alerts": [{"status": status, "labels": {"severity": "critical"}, "annotations": {}}],
    }
    response = await client.post(PATH, json=data)
    assert response.status == 200
    assert phones[0].data["title"] == title
    assert phones[0].data["message"] == "Öffne Vink für Einzelheiten."


async def test_revoked_fallback_no_longer_contacts_phones(
    hass: HomeAssistant,
    client: TestClient[Any, Any],
    aioclient_mock: AiohttpClientMocker,
    phones: list[ServiceCall],
) -> None:
    [entry] = hass.config_entries.async_loaded_entries("vink")
    aioclient_mock.clear_requests()
    mock_standard_endpoints(
        aioclient_mock, info={**INFO_PAYLOAD, "freigaben": {"ersatzweg": False}}
    )
    await entry.runtime_data.coordinator.async_refresh()
    response = await client.post(PATH, json=payload(alert("Test")))
    assert response.status == 403
    assert phones == []
