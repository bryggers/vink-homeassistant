"""Tests for Assist: sentences, answers, and intents."""

from typing import Any

import aiohttp
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.vink.const import (
    CONF_MAINTENANCE_MINUTES,
    INTENT_ACTIVE_ALARMS,
    INTENT_END_MAINTENANCE,
    INTENT_START_MAINTENANCE,
)
from homeassistant.components.conversation import async_converse
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import intent
from homeassistant.setup import async_setup_component

from .conftest import (
    ALARM_BACKUP,
    ALARM_BATTERY,
    ALARM_WATER,
    API,
    INFO_PAYLOAD,
    advance,
    alarm,
    alarms_payload,
    maintenance_payload,
    make_entry,
    mock_standard_endpoints,
    requests,
    setup_entry,
)

pytestmark = pytest.mark.usefixtures("disable_sse")

ALARMS_DE = (
    "2 Alarme, davon 1 kritisch: Wasser erkannt (Melder Keller) und "
    "Batterien schwach (Bewegungsmelder Flur 1 %). Einer ist stummgeschaltet."
)
ALARMS_EN = (
    "2 alarms, 1 of them critical: Wasser erkannt (Melder Keller) and "
    "Batterien schwach (Bewegungsmelder Flur 1 %). One is silenced."
)
STARTED_DE = "Die Wartung läuft für {}. Kritische Alarme meldet Vink weiter."
STARTED_EN = "Maintenance is on for {}. Vink still reports critical alarms."
MAINTENANCE = {"bis": "2026-12-22T03:00:00.000Z"}


@pytest.fixture(autouse=True)
async def conversation(hass: HomeAssistant) -> None:
    """Set up the built-in conversation agent."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "conversation", {})


async def say(hass: HomeAssistant, text: str, language: str = "de") -> str:
    """Say something to Assist and return what it answers."""
    result = await async_converse(hass, text, None, Context(), language=language)
    return str(result.response.speech["plain"]["speech"])


@pytest.mark.parametrize(
    ("text", "language"),
    [
        ("Gibt es Alarme?", "de"),
        ("Gibt es gerade irgendwelche Störungen?", "de"),
        ("Gibt es ein Problem im Haus?", "de"),
        ("Welche Alarme gibt es?", "de"),
        ("Wie viele Alarme gibt es gerade?", "de"),
        ("Welche Alarme sind aktiv?", "de"),
        ("Was ist kaputt?", "de"),
        ("Was ist gerade im Haus kaputt?", "de"),
        ("Was stimmt nicht?", "de"),
        ("Ist etwas kaputt?", "de"),
        ("Are there any alarms?", "en"),
        ("Are there alerts right now?", "en"),
        ("Is there a problem in the house?", "en"),
        ("Which alarms are active?", "en"),
        ("What alerts are there?", "en"),
        ("How many alarms are there?", "en"),
        ("What's broken?", "en"),
        ("What is wrong at home?", "en"),
        ("Is anything broken?", "en"),
    ],
)
async def test_active_alarms(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    text: str,
    language: str,
) -> None:
    """Test the question works in many words, and is answered in its language."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    assert await say(hass, text, language) == (ALARMS_DE if language == "de" else ALARMS_EN)


@pytest.mark.parametrize(
    ("alarms", "german", "english"),
    [
        ([], "Es gibt gerade keine Alarme.", "There are no alarms right now."),
        (
            [ALARM_BACKUP, {**ALARM_BATTERY, "stumm": True}],
            "2 sind stummgeschaltet.",
            "2 are silenced.",
        ),
        (
            [ALARM_WATER],
            "Ein kritischer Alarm: Wasser erkannt (Melder Keller).",
            "One critical alarm: Wasser erkannt (Melder Keller).",
        ),
        (
            # Nobody wants to listen to several lines, or to one that never ends
            [alarm(1, "Backup fehlt", text="Server\nNAS")],
            "Ein Alarm: Backup fehlt.",
            "One alarm: Backup fehlt.",
        ),
        (
            [alarm(number, f"Alarm {number}", text="x" * 81) for number in range(1, 9)],
            "8 Alarme: Alarm 1, Alarm 2, Alarm 3, Alarm 4, Alarm 5 und 3 weitere.",
            "8 alarms: Alarm 1, Alarm 2, Alarm 3, Alarm 4, Alarm 5 and 3 more.",
        ),
    ],
)
async def test_answers(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    alarms: list[dict[str, Any]],
    german: str,
    english: str,
) -> None:
    """Test the answer sounds natural for any number of alarms."""
    await setup_entry(hass, aioclient_mock, mock_config_entry, alarme=alarms_payload(*alarms))
    assert await say(hass, "Gibt es Alarme?") == german
    assert await say(hass, "Are there any alarms?", "en") == english


async def test_no_all_clear_without_an_answer(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test nobody hears that everything is fine while a Vink does not answer."""
    away = make_entry(unique_id="other", data={"url": "http://vink2.example.net"})
    away.add_to_hass(hass)
    for path in ("info", "alarme", "stumm"):
        aioclient_mock.get(
            f"http://vink2.example.net/api/v1/{path}", exc=aiohttp.ClientError("down")
        )
    here = make_entry()
    await setup_entry(hass, aioclient_mock, here, alarme=alarms_payload())
    assert await say(hass, "Gibt es Alarme?") == "Vink antwortet gerade nicht."

    # What is known is worth telling, the worst first across all of them
    aioclient_mock.clear_requests()
    mock_standard_endpoints(aioclient_mock, alarme=alarms_payload(ALARM_BATTERY))
    mock_standard_endpoints(
        aioclient_mock,
        base_url="http://vink2.example.net",
        info={**INFO_PAYLOAD, "instanz_id": "other"},
        alarme=alarms_payload(ALARM_WATER),
    )
    await here.runtime_data.coordinator.async_refresh()
    assert (await say(hass, "Gibt es Alarme?")).startswith("Ein Alarm: Batterien schwach")
    await away.runtime_data.coordinator.async_refresh()
    assert (await say(hass, "Gibt es Alarme?")).startswith(
        "2 Alarme, davon 1 kritisch: Wasser erkannt"
    )


@pytest.mark.parametrize(
    ("text", "language", "minutes", "answer"),
    [
        ("Starte Wartung für zwei Stunden in Vink", "de", 120, STARTED_DE.format("2 Stunden")),
        ("Starte die Wartung in Vink", "de", 45, STARTED_DE.format("45 Minuten")),
        (
            "Bitte beginne eine Wartung in Vink für eine halbe Stunde.",
            "de",
            30,
            STARTED_DE.format("30 Minuten"),
        ),
        (
            "Starte in Vink für 90 Minuten die Wartung",
            "de",
            90,
            STARTED_DE.format("1 Stunde und 30 Minuten"),
        ),
        ("Starte in Vink eine Wartung für einen Tag", "de", 1440, STARTED_DE.format("1 Tag")),
        ("Schalte Vink für 10 Minuten stumm", "de", 10, STARTED_DE.format("10 Minuten")),
        ("Start maintenance for two hours in Vink", "en", 120, STARTED_EN.format("2 hours")),
        ("Start maintenance in Vink", "en", 45, STARTED_EN.format("45 minutes")),
        ("Please begin maintenance in Vink for half an hour", "en", 30, None),
        ("Silence Vink for an hour", "en", 60, STARTED_EN.format("1 hour")),
    ],
)
async def test_start_maintenance(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    text: str,
    language: str,
    minutes: int,
    answer: str | None,
) -> None:
    """Test maintenance takes as long as someone said, or as usual."""
    entry = make_entry(options={CONF_MAINTENANCE_MINUTES: 45})
    await setup_entry(hass, aioclient_mock, entry)
    aioclient_mock.post(f"{API}/wartung", json=MAINTENANCE)
    assert await say(hass, text, language) == (answer or STARTED_EN.format("30 minutes"))
    assert requests(aioclient_mock, "POST", "/wartung") == [
        {"minuten": minutes, "auch_kritisches": False}
    ]


@pytest.mark.parametrize(
    ("text", "language", "answer"),
    [
        (
            "Starte Wartung für immer in Vink",
            "de",
            "Wie lange, habe ich nicht verstanden. Sag zum Beispiel: für zwei Stunden.",
        ),
        (
            "Start maintenance for a while in Vink",
            "en",
            "I did not get how long. Say for example: for two hours.",
        ),
        (
            "Starte Wartung für acht Tage in Vink",
            "de",
            "So lange geht es nicht, eine Wartung dauert höchstens 7 Tage.",
        ),
    ],
)
async def test_unclear_duration(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    text: str,
    language: str,
    answer: str,
) -> None:
    """Test alarms are not silenced for a time nobody asked for."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    assert await say(hass, text, language) == answer
    assert not requests(aioclient_mock, "POST", "/wartung")


@pytest.mark.parametrize(
    ("ended", "german", "english"),
    [
        (True, "Die Wartung ist beendet.", "Maintenance is over."),
        (False, "Es läuft gerade keine Wartung.", "There is no maintenance right now."),
    ],
)
async def test_end_maintenance(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    ended: bool,
    german: str,
    english: str,
) -> None:
    """Test maintenance can be ended by voice as well."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    aioclient_mock.delete(f"{API}/wartung", json={"beendet": ended})
    assert await say(hass, "Beende die Wartung in Vink") == german
    assert await say(hass, "End maintenance in Vink", "en") == english


@pytest.mark.parametrize(
    ("answer", "german", "english"),
    [
        (
            {"status": 403, "json": {"fehler": "x"}},
            "Der Schlüssel für Vink erlaubt das nicht.",
            "The key for Vink does not allow that.",
        ),
        (
            {"exc": aiohttp.ClientError("down")},
            "Vink antwortet gerade nicht.",
            "Vink does not answer right now.",
        ),
        (
            {"status": 400, "json": {"fehler": "Zu lang."}},
            "Vink lehnt das ab: Zu lang.",
            "Vink refused: Zu lang.",
        ),
    ],
)
async def test_errors_are_spoken(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    answer: dict[str, Any],
    german: str,
    english: str,
) -> None:
    """Test nobody believes that alarms are silent when they are not."""
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    aioclient_mock.post(f"{API}/wartung", **answer)
    aioclient_mock.delete(f"{API}/wartung", **answer)
    assert await say(hass, "Starte die Wartung in Vink") == german
    assert await say(hass, "End maintenance in Vink", "en") == english


async def test_intents(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    """Test custom sentences and other agents can use the same intents."""

    async def _handle(
        intent_type: str, slots: dict[str, Any] | None = None, language: str = "de"
    ) -> tuple[str, intent.IntentResponseType, intent.IntentResponseErrorCode | None]:
        response = await intent.async_handle(hass, "test", intent_type, slots, language=language)
        speech = response.speech["plain"]["speech"]
        return speech, response.response_type, response.error_code

    # Vink has to be known to Home Assistant for the intents to exist
    await setup_entry(hass, aioclient_mock, mock_config_entry)
    aioclient_mock.post(f"{API}/wartung", json=MAINTENANCE)
    aioclient_mock.delete(f"{API}/wartung", json={"beendet": True})
    query, done, error = (
        intent.IntentResponseType.QUERY_ANSWER,
        intent.IntentResponseType.ACTION_DONE,
        intent.IntentResponseType.ERROR,
    )
    failed = intent.IntentResponseErrorCode.FAILED_TO_HANDLE
    assert await _handle(INTENT_ACTIVE_ALARMS) == (ALARMS_DE, query, None)
    assert await _handle(INTENT_ACTIVE_ALARMS, language="en") == (ALARMS_EN, query, None)
    duration = {"duration": {"value": "2 hours"}}
    started = await _handle(INTENT_START_MAINTENANCE, duration, "en")
    assert started == (STARTED_EN.format("2 hours"), done, None)
    assert (await _handle(INTENT_START_MAINTENANCE))[1:] == (done, None)
    unclear = {"duration": {"value": "a while"}}
    assert (await _handle(INTENT_START_MAINTENANCE, unclear))[1:] == (error, failed)
    with pytest.raises(intent.InvalidSlotInfo):
        await _handle(INTENT_START_MAINTENANCE, {"duration": {"value": " "}})
    assert (await _handle(INTENT_END_MAINTENANCE))[1:] == (done, None)

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert await _handle(INTENT_ACTIVE_ALARMS) == ("Vink ist gerade nicht verbunden.", query, None)
    for intent_type in (INTENT_START_MAINTENANCE, INTENT_END_MAINTENANCE):
        assert await _handle(intent_type, language="en") == (
            "Vink is not connected right now.",
            error,
            failed,
        )


async def test_sentences_disappear_with_the_last_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test sentences are registered once, and only while Vink is set up."""
    first = make_entry()
    second = make_entry(unique_id="other")
    first.add_to_hass(hass)
    await setup_entry(hass, aioclient_mock, second)
    question = "Was ist kaputt?"
    assert first.state is second.state
    assert await hass.config_entries.async_unload(first.entry_id)
    assert await say(hass, question) == ALARMS_DE
    assert await hass.config_entries.async_unload(second.entry_id)
    assert "Wasser" not in await say(hass, question)
    assert await hass.config_entries.async_setup(second.entry_id)
    await hass.async_block_till_done()
    assert await say(hass, question) == ALARMS_DE


async def test_muted_critical_is_not_an_all_clear(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    await setup_entry(
        hass,
        aioclient_mock,
        mock_config_entry,
        alarme=alarms_payload({**ALARM_WATER, "stumm": True}),
    )
    answer = await say(hass, "Gibt es Alarme?")
    assert "keine Alarme" not in answer
    assert "kritisch" in answer
    assert "stummgeschaltet" in answer


async def test_unconfirmed_empty_is_not_an_all_clear(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    stale = alarms_payload()
    stale["zahlen"].update(gilt=False, stand_um=None)
    await setup_entry(hass, aioclient_mock, mock_config_entry, alarme=stale)
    assert "nicht bestätigt" in await say(hass, "Gibt es Alarme?")


@pytest.mark.parametrize(
    ("de", "en", "german", "english"),
    [
        (
            "Welche Alarme sind kritisch?",
            "Which alarms are critical?",
            "Wasser erkannt",
            "Wasser erkannt",
        ),
        (
            "Welche Alarme sind stummgeschaltet?",
            "Which alerts are silenced?",
            "Backup fehlt",
            "Backup fehlt",
        ),
        (
            "Wie lange läuft die Wartung noch?",
            "How much maintenance time is left?",
            "37 Minuten",
            "37 minutes",
        ),
        (
            "Sind alle Meldungen übertragen?",
            "Have all reports been sent?",
            "noch nicht bestätigt",
            "yet to confirm",
        ),
        ("Ist Vink erreichbar?", "Is Vink reachable?", "gerade bestätigt", "just confirmed"),
        (
            "Wann gab es den letzten Alarm?",
            "When was the last alarm?",
            "19.12.2026 um 01:13",
            "2026-12-19 at 01:13",
        ),
    ],
)
async def test_specific_questions(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    de: str,
    en: str,
    german: str,
    english: str,
) -> None:
    freezer.move_to("2026-12-22T01:00:00Z")
    await setup_entry(
        hass,
        aioclient_mock,
        make_entry(),
        stumm=maintenance_payload("2026-12-22T01:37:00Z", auch_kritisches=True),
    )
    assert german in await say(hass, de)
    assert english in await say(hass, en, "en")


async def test_maintenance_requires_an_unambiguous_target(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    base = "http://vink2.example.net"
    second = make_entry(unique_id="other", data={"url": base})
    second.add_to_hass(hass)
    mock_standard_endpoints(
        aioclient_mock,
        base_url=base,
        info={**INFO_PAYLOAD, "instanz_id": "other", "haushalt_name": "Ferienhaus"},
    )
    await setup_entry(hass, aioclient_mock, make_entry())
    aioclient_mock.post(f"{base}/api/v1/wartung", json=MAINTENANCE)
    aioclient_mock.delete(f"{base}/api/v1/wartung", json={"beendet": True})
    for query in (
        "Starte Wartung in Vink",
        "Beende Wartung in Vink",
        "Beende Wartung in Vink im Gartenhaus",
    ):
        assert "eindeutigen Haushalt" in await say(hass, query)
    assert not requests(aioclient_mock, "POST", "/wartung")
    assert not requests(aioclient_mock, "DELETE", "/wartung")
    assert "2 Stunden" in await say(hass, "Starte Wartung für zwei Stunden in Vink im Ferienhaus")
    assert "beendet" in await say(hass, "Beende Wartung in Vink im Ferienhaus")
    assert [
        str(url) for _, url, _, _ in aioclient_mock.mock_calls if url.path.endswith("/wartung")
    ] == [f"{base}/api/v1/wartung"] * 2
    assert "Wasser" in await say(hass, "Welche Alarme sind kritisch im Ferienhaus?")


async def test_only_granted_information_is_spoken(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    await setup_entry(hass, aioclient_mock, make_entry(), info={**INFO_PAYLOAD, "freigaben": {}})
    response = await say(hass, "Gibt es Alarme?")
    assert "2 Alarme" in response
    assert "Keller" not in response
    assert await say(hass, "Welche Alarme sind kritisch?") == "Ein kritischer Alarm ist offen."
    assert "Backup" not in await say(hass, "Was ist stummgeschaltet?")
    assert "Zugriff auf den Alarmverlauf" in await say(hass, "Wann gab es den letzten Alarm?")
    assert "erlaubt das nicht" in await say(hass, "Beende Wartung in Vink")
    assert "erlaubt das nicht" in await say(hass, "Sind alle Meldungen übertragen?")
    assert len(requests(aioclient_mock, "GET", "/alarme")) == 1
    assert not requests(aioclient_mock, "DELETE", "/wartung")


async def test_delivery_question_distinguishes_waiting_from_accepted(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    await setup_entry(hass, aioclient_mock, make_entry())
    await hass.services.async_call(
        "vink", "report_alarm", {"title": "Test", "message": "Offen"}, blocking=True
    )
    assert "wartet" in await say(hass, "Sind alle Meldungen übertragen?")
    await advance(hass, freezer, 2)
    assert "übernommen" in await say(hass, "Sind alle Meldungen übertragen?")


async def test_status_intent_and_unconfirmed_sources(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    stale = alarms_payload()
    stale["zahlen"]["gilt"] = False
    await setup_entry(hass, aioclient_mock, make_entry(), alarme=stale)
    assert "nicht bestätigt" in await say(hass, "Ist Vink erreichbar?")
    result = await intent.async_handle(
        hass, "test", "VinkStatus", {"topic": {"value": "critical"}}, language="de"
    )
    assert "nicht bestätigt" in result.speech["plain"]["speech"]
    assert result.response_type == intent.IntentResponseType.QUERY_ANSWER


async def test_status_questions_handle_unavailable_and_empty_history(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to("2026-12-22T01:03:00Z")
    entry = make_entry()
    await setup_entry(hass, aioclient_mock, entry, alarme=alarms_payload())
    assert "3 Minuten" in await say(hass, "Ist Vink erreichbar?")
    assert "keine offenen" in await say(hass, "Welche Alarme sind kritisch?")
    assert "kein Alarm" in await say(hass, "Was ist stummgeschaltet?")
    assert "keine Wartung" in await say(hass, "Wie lange läuft die Wartung noch?")
    assert "keinen Alarm" in await say(hass, "Wann war der letzte Alarm?")
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{API}/alarme", exc=aiohttp.ClientError("offline"))
    mock_standard_endpoints(aioclient_mock)
    assert "antwortet gerade nicht" in await say(hass, "Wann war der letzte Alarm?")
    assert "antwortet gerade nicht" in await say(hass, "Ist Vink erreichbar?")
