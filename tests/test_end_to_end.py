"""Test everything together over real HTTP.

A small server plays Vink as its API contract describes it: it compares complete
lists of alarms, tells everybody who listens, tries out the webhook before it
accepts it, and uses it for alarms because it reaches no phone. The forms go through
the API of Home Assistant, like those in the browser do.
"""

import asyncio
from collections.abc import AsyncGenerator, Callable, Generator
from datetime import UTC, datetime, timedelta
import json
from typing import Any
from unittest.mock import patch

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestClient, TestServer
import pytest
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.vink.const import (
    CONF_FALLBACK,
    CONF_HOME_ASSISTANT_URL,
    CONF_NOTIFY_ENTITIES,
    CONF_REPLACE_FALLBACK,
    CONF_SENSORS,
    DOMAIN,
)
from homeassistant.components.notify import DATA_COMPONENT, NotifyEntity, NotifyEntityFeature
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY, CONF_URL, CONF_WEBHOOK_ID, STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant, State
from homeassistant.setup import async_setup_component

from .conftest import API_KEY, INSTANCE_ID, PHONE, features

SEVERITIES = ("critical", "warning", "info")


def now() -> str:
    """Return the time the way Vink writes it."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class FakeVink:
    """The part of Vink this integration talks to."""

    def __init__(self) -> None:
        """Start without alarms, phones, and connections."""
        self.alarms: dict[str, dict[str, Any]] = {}
        self.connected: dict[str, Any] | None = None
        self.other_fallback = False
        self.maintenance: dict[str, Any] | None = None
        self.webhook_answers: list[int] = []
        self.reports = 0
        self._streams: set[asyncio.Queue[tuple[str, dict[str, Any]] | None]] = set()

    def app(self) -> web.Application:
        """Return the routes under /api/v1."""

        @web.middleware
        async def _check_request(request: web.Request, handler: Any) -> web.StreamResponse:
            if request.headers.get("Authorization") != f"Bearer {API_KEY}":
                return web.json_response({"fehler": "Ungültiger Schlüssel"}, status=401)
            if request.method != "GET" and "Content-Type" not in request.headers:
                message = f"Cross-site {request.method} form submissions are forbidden"
                return web.json_response({"message": message}, status=403)
            response: web.StreamResponse = await handler(request)
            return response

        app = web.Application(middlewares=[_check_request])
        app.router.add_get("/api/v1/info", self._info)
        app.router.add_get("/api/v1/alarme", self._list)
        app.router.add_put("/api/v1/alarme", self._report)
        app.router.add_get("/api/v1/stumm", self._silences)
        app.router.add_post("/api/v1/wartung", self._start_maintenance)
        app.router.add_delete("/api/v1/wartung", self._end_maintenance)
        app.router.add_get("/api/v1/ereignisse", self._stream)
        app.router.add_post("/api/v1/verbund", self._connect)
        app.router.add_delete("/api/v1/verbund/home_assistant", self._disconnect)
        app.on_shutdown.append(self._close_streams)
        return app

    async def _close_streams(self, _: web.Application) -> None:
        """End open streams, the server would wait a minute for them otherwise."""
        for queue in self._streams:
            queue.put_nowait(None)

    def _emit(self, name: str, data: dict[str, Any]) -> None:
        for queue in self._streams:
            queue.put_nowait((name, data))

    @property
    def fallback_url(self) -> str | None:
        """Return the webhook of Home Assistant."""
        return self.connected.get("ersatz_url") if self.connected else None

    async def _info(self, _: web.Request) -> web.Response:
        has_fallback = self.other_fallback or self.fallback_url is not None
        connected = self.connected is not None
        return web.json_response(features(ersatzweg=has_fallback, home_assistant=connected))

    async def _list(self, _: web.Request) -> web.Response:
        alarms = sorted(
            self.alarms.values(), key=lambda alarm: SEVERITIES.index(alarm["labels"]["severity"])
        )
        counts = {
            german: sum(alarm["labels"]["severity"] == severity for alarm in alarms)
            for severity, german in zip(SEVERITIES, ("kritisch", "warnung", "info"), strict=True)
        }
        return web.json_response(
            {
                "jetzt": now(),
                "zahlen": {
                    "gilt": True,
                    "stand_um": now(),
                    "alle": len(alarms),
                    "laut": len(alarms),
                    **counts,
                    "stumm": 0,
                },
                "alarme": [
                    {
                        "id": alarm["id"],
                        "name": alarm["labels"]["alertname"],
                        "titel": alarm["annotations"]["summary"],
                        "text": alarm["annotations"]["description"],
                        "schwere": alarm["labels"]["severity"],
                        "zustand": "feuert",
                        "stumm": False,
                        "beginn": alarm["startsAt"],
                        "ende": None,
                        "labels": alarm["labels"],
                        "von_dir": True,
                        "link": None,
                        "pfad": f"/alarm/{alarm['id']}",
                    }
                    for alarm in alarms
                ],
            }
        )

    async def _report(self, request: web.Request) -> web.Response:
        """Take over a complete list and tell everybody what is new or gone."""
        self.reports += 1
        reported = {
            json.dumps(alarm["labels"], sort_keys=True): alarm
            for alarm in (await request.json())["alarme"]
        }
        gone = [self.alarms.pop(key) for key in self.alarms.keys() - reported.keys()]
        new = []
        for key, alarm in reported.items():
            if key not in self.alarms:
                new.append(alarm)
            number = self.alarms.get(key, {}).get("id", 100 + len(self.alarms))
            self.alarms[key] = {**alarm, "id": number}
        for alarm in new:
            await self._notify("alarm", alarm)
        for alarm in gone:
            await self._notify("entwarnung", alarm)
        if new or gone:
            self._emit("alarme", {})
        return web.json_response(
            {"feuernd": len(self.alarms), "neu": len(new), "behoben": len(gone)}
        )

    async def _notify(self, kind: str, alarm: dict[str, Any]) -> None:
        """Send a notification, which goes to the webhook because there is no phone."""
        self._emit(
            "mitteilung",
            {
                "art": kind,
                "name": alarm["labels"]["alertname"],
                "titel": alarm["annotations"]["summary"],
                "text": alarm["annotations"]["description"],
                "schwere": alarm["labels"]["severity"],
                "feuernd": int(kind == "alarm"),
                "behoben": int(kind != "alarm"),
                "alarm_ids": [1],
                "link": None,
            },
        )
        if self.fallback_url is not None:
            await self._call_webhook(self.fallback_url, kind == "alarm", alarm)

    async def _call_webhook(self, url: str, firing: bool, alarm: dict[str, Any]) -> int:
        """Send an alarm in the format of Alertmanager, like Vink does."""
        status = "firing" if firing else "resolved"
        labels, annotations = alarm["labels"], alarm["annotations"]
        payload = {
            "version": "4",
            "groupKey": "{}",
            "truncatedAlerts": 0,
            "status": status,
            "receiver": "vink",
            "groupLabels": {"alertname": labels["alertname"]},
            "commonLabels": labels,
            "commonAnnotations": annotations,
            "externalURL": "",
            "alerts": [
                {
                    "status": status,
                    "labels": labels,
                    "annotations": annotations,
                    "startsAt": now(),
                    "endsAt": "0001-01-01T00:00:00Z",
                    "generatorURL": "",
                    "fingerprint": "x",
                }
            ],
        }
        async with (
            ClientSession() as session,
            session.post(url, json=payload, allow_redirects=False) as answer,
        ):
            self.webhook_answers.append(answer.status)
            return answer.status

    async def _silences(self, _: web.Request) -> web.Response:
        return web.json_response({"wartung": self.maintenance, "stumm": []})

    async def _start_maintenance(self, request: web.Request) -> web.Response:
        body = await request.json()
        end = datetime.now(UTC) + timedelta(minutes=body["minuten"])
        until = end.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        self.maintenance = {
            "bis": until,
            "anlass": body.get("anlass", "Wartung"),
            "auch_kritisches": body["auch_kritisches"],
        }
        self._emit("alarme", {})
        return web.json_response({"bis": until})

    async def _end_maintenance(self, _: web.Request) -> web.Response:
        ended, self.maintenance = self.maintenance is not None, None
        self._emit("alarme", {})
        return web.json_response({"beendet": ended})

    async def _stream(self, request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await response.write(b"retry: 5000\n\n: herzschlag\n\n")
        queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()
        self._streams.add(queue)
        try:
            while (event := await queue.get()) is not None:
                name, data = event
                await response.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode())
        finally:
            self._streams.discard(queue)
        return response

    async def _connect(self, request: web.Request) -> web.Response:
        body = await request.json()
        if (url := body.get("ersatz_url")) is not None:
            if self.other_fallback and not body["ersetzen"]:
                return web.json_response({"fehler": "Schon ein anderer Ersatzweg."}, status=409)
            probe = {
                "labels": {"alertname": "VinkProbe", "severity": "info"},
                "annotations": {"summary": "Probe von Vink", "description": "Probe"},
            }
            if (status := await self._call_webhook(url, True, probe)) != 200:
                return web.json_response({"fehler": f"HTTP {status}"}, status=422)
        self.connected = body
        return web.json_response(
            {"app": "vink", "instanz_id": INSTANCE_ID, "version": "0.2.0", "gegenseitig": True}
        )

    async def _disconnect(self, _: web.Request) -> web.Response:
        self.connected = None
        return web.json_response({"app": "home_assistant", "getrennt": True})


class FakePhone(NotifyEntity):
    """Notify entity like the one of the Home Assistant app."""

    _attr_name = "Phone Anna"
    _attr_supported_features = NotifyEntityFeature.TITLE

    def __init__(self) -> None:
        """Start without any notification."""
        self.received: list[tuple[str | None, str]] = []

    async def async_send_message(self, message: str, title: str | None = None) -> None:
        """Keep the notification."""
        self.received.append((title, message))


@pytest.fixture(autouse=True)
def impatient() -> Generator[None]:
    """Do not wait for real before a report or a refresh."""
    with (
        patch("custom_components.vink.reporter.REPORT_DELAY", timedelta(seconds=0.02)),
        patch("custom_components.vink.coordinator.SSE_REFRESH_COOLDOWN", 0.02),
    ):
        yield


@pytest.fixture
async def vink() -> FakeVink:
    """Return the fake Vink."""
    return FakeVink()


@pytest.fixture
async def vink_url(vink: FakeVink) -> AsyncGenerator[str]:
    """Run the fake Vink and return its address."""
    async with TestServer(vink.app()) as server:
        yield str(server.make_url("")).rstrip("/")


@pytest.fixture
async def phone(hass: HomeAssistant) -> FakePhone:
    """Add a phone."""
    phone = FakePhone()
    assert await async_setup_component(hass, "notify", {})
    await hass.data[DATA_COMPONENT].async_add_entities([phone])
    return phone


@pytest.fixture
async def browser(hass: HomeAssistant, hass_client: ClientSessionGenerator) -> TestClient[Any, Any]:
    """Return a client with the rights of an administrator."""
    assert await async_setup_component(hass, "config", {})
    assert await async_setup_component(hass, "webhook", {})
    client: TestClient[Any, Any] = await hass_client()
    return client


async def wait_until(hass: HomeAssistant, condition: Callable[[], object]) -> None:
    """Wait for something that happens on the other side of the connection."""
    async with asyncio.timeout(5):
        while not condition():  # noqa: ASYNC110
            await asyncio.sleep(0.01)
    await hass.async_block_till_done()


def state(hass: HomeAssistant, entity_id: str) -> State:
    """Return a state that has to exist."""
    found = hass.states.get(entity_id)
    assert found is not None, entity_id
    return found


async def send(browser: TestClient[Any, Any], path: str, **data: Any) -> dict[str, Any]:
    """Send a form through the API of Home Assistant and return what comes next."""
    response = await browser.post(f"/api/config/config_entries/{path}", json=data)
    assert response.status == 200, await response.text()
    result: dict[str, Any] = await response.json()
    return result


async def set_up(
    hass: HomeAssistant, browser: TestClient[Any, Any], vink_url: str, **connect: Any
) -> dict[str, Any]:
    """Go through both forms, and return what follows."""
    form = await send(browser, "flow", handler=DOMAIN)
    assert form["step_id"] == "user"
    form = await send(
        browser, f"flow/{form['flow_id']}", **{CONF_URL: vink_url, CONF_API_KEY: API_KEY}
    )
    assert form["step_id"] == "connect"
    result = await send(browser, f"flow/{form['flow_id']}", **connect)
    await hass.async_block_till_done()
    return result


async def test_from_setup_to_removal(
    hass: HomeAssistant,
    browser: TestClient[Any, Any],
    vink: FakeVink,
    vink_url: str,
    phone: FakePhone,
) -> None:
    """Test an alarm on its way to a phone and back, maintenance, and cleaning up."""
    ha_url = str(browser.make_url("")).rstrip("/")
    result = await set_up(
        hass,
        browser,
        vink_url,
        **{
            CONF_FALLBACK: True,
            CONF_NOTIFY_ENTITIES: [PHONE],
            CONF_HOME_ASSISTANT_URL: ha_url,
        },
    )
    assert result["type"] == "create_entry"
    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert entry.state is ConfigEntryState.LOADED
    # Vink has tried out the webhook, and nobody noticed
    assert vink.webhook_answers == [200]
    assert phone.received == []
    assert vink.fallback_url == f"{ha_url}/api/webhook/{entry.data[CONF_WEBHOOK_ID]}"
    await wait_until(hass, lambda: entry.runtime_data.coordinator.sse_connected)
    await wait_until(hass, lambda: vink.reports)

    # An alarm goes to Vink, which reaches no phone and sends it back
    data = {"title": "Freezer too warm", "message": "-9 °C", "severity": "critical"}
    await hass.services.async_call(DOMAIN, "report_alarm", data, blocking=True)
    await wait_until(hass, lambda: phone.received)
    assert phone.received == [("Freezer too warm", "-9 °C")]
    await wait_until(hass, lambda: state(hass, "sensor.vink_musterhaus_active_alarms").state == "1")
    assert state(hass, "binary_sensor.vink_musterhaus_critical_alarm").state == STATE_ON
    [alarm] = state(hass, "sensor.vink_musterhaus_active_alarms").attributes["alarms"]
    assert alarm["link"] == f"{vink_url}/alarm/100"
    event = state(hass, "event.vink_musterhaus_notification")
    assert event.attributes["event_type"] == "critical"

    await hass.services.async_call(
        DOMAIN, "resolve_alarm", {"name": "HaFreezerTooWarm"}, blocking=True
    )
    await wait_until(hass, lambda: len(phone.received) == 2)
    assert phone.received[1] == ("Resolved: Freezer too warm", "-9 °C")
    await wait_until(
        hass,
        lambda: state(hass, "binary_sensor.vink_musterhaus_critical_alarm").state == STATE_OFF,
    )
    event = state(hass, "event.vink_musterhaus_notification")
    assert event.attributes["event_type"] == "resolved"

    # Maintenance that somebody else starts in Vink shows up here
    switch = "switch.vink_musterhaus_maintenance"
    for service, expected in (("turn_on", STATE_ON), ("turn_off", STATE_OFF)):
        await hass.services.async_call(
            "switch", service, target={"entity_id": switch}, blocking=True
        )
        assert state(hass, switch).state == expected
        assert (vink.maintenance is not None) is (expected == STATE_ON)
    end = datetime.now(UTC) + timedelta(seconds=0.6)
    vink.maintenance = {"bis": end.isoformat(), "anlass": "Umbau", "auch_kritisches": False}
    vink._emit("alarme", {})
    await wait_until(hass, lambda: state(hass, switch).state == STATE_ON)
    # Vink says nothing about the end, but it comes
    await wait_until(hass, lambda: state(hass, switch).state == STATE_OFF)
    assert datetime.now(UTC) >= end

    # Nothing stays behind
    await hass.services.async_call(DOMAIN, "report_alarm", data, blocking=True)
    await wait_until(hass, lambda: vink.alarms)
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert vink.alarms == {}
    assert vink.connected is None


async def test_options_through_the_browser(
    hass: HomeAssistant, browser: TestClient[Any, Any], vink: FakeVink, vink_url: str
) -> None:
    """Test a watched sensor becomes an alarm, and every form can be displayed."""
    await set_up(hass, browser, vink_url, **{CONF_FALLBACK: False})
    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert vink.connected is not None
    assert vink.fallback_url is None

    for step in ("settings", "connect", "report"):
        menu = await send(browser, "options/flow", handler=entry.entry_id)
        assert menu["menu_options"] == ["report", "settings", "connect"]
        form = await send(browser, f"options/flow/{menu['flow_id']}", next_step_id=step)
        assert form["step_id"] == step
        assert all(field["selector"] for field in form["data_schema"])

    hass.states.async_set("binary_sensor.cellar", STATE_ON, {"device_class": "moisture"})
    saved = await send(
        browser, f"options/flow/{form['flow_id']}", **{CONF_SENSORS: ["binary_sensor.cellar"]}
    )
    assert saved["type"] == "create_entry"
    await wait_until(hass, lambda: vink.alarms)
    [alarm] = vink.alarms.values()
    assert alarm["labels"]["alertname"] == "HaMoisture"
    hass.states.async_set("binary_sensor.cellar", STATE_OFF)
    await wait_until(hass, lambda: not vink.alarms)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_vink_does_not_reach_home_assistant(
    hass: HomeAssistant,
    browser: TestClient[Any, Any],
    vink: FakeVink,
    vink_url: str,
    phone: FakePhone,
) -> None:
    """Test the form says why the webhook does not work, and the setup goes on."""
    vink.other_fallback = True
    fallback = {
        CONF_FALLBACK: True,
        CONF_NOTIFY_ENTITIES: [PHONE],
        # Something answers there, but it is Vink itself
        CONF_HOME_ASSISTANT_URL: vink_url,
    }
    form = await set_up(hass, browser, vink_url, **fallback)
    assert form["errors"] == {CONF_FALLBACK: "fallback_conflict"}
    form = await send(
        browser, f"flow/{form['flow_id']}", **fallback, **{CONF_REPLACE_FALLBACK: True}
    )
    assert form["errors"] == {CONF_HOME_ASSISTANT_URL: "fallback_not_found"}
    assert form["description_placeholders"] == {"reason": "HTTP 401"}
    assert vink.connected is None

    result = await send(browser, f"flow/{form['flow_id']}", **{CONF_FALLBACK: False})
    await hass.async_block_till_done()
    assert result["type"] == "create_entry"
    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert entry.state is ConfigEntryState.LOADED
    # Declining the replacement must leave the other fallback untouched.
    assert vink.connected is None
    assert vink.other_fallback
    assert vink.fallback_url is None
    assert phone.received == []
    assert await hass.config_entries.async_unload(entry.entry_id)
