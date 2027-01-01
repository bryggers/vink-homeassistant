"""Assist intent handlers and built-in sentences for Vink."""

from collections.abc import Callable, Coroutine, Sequence
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Final

import probatio as vol

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import intent
from homeassistant.util import dt as dt_util

from .api import VinkApiError, VinkAuthError, VinkConnectionError
from .const import (
    CONF_MAINTENANCE_MINUTES,
    DEFAULT_MAINTENANCE_MINUTES,
    DOMAIN,
    INTENT_ACTIVE_ALARMS,
    INTENT_END_MAINTENANCE,
    INTENT_START_MAINTENANCE,
    INTENT_STATUS,
    MAX_DAYS,
    MAX_MAINTENANCE,
    SEVERITIES,
)
from .coordinator import VinkCoordinator
from .data import VinkConfigEntry
from .durations import parse_duration, say_duration
from .helpers import whole_minutes
from .models import VinkAlarm
from .texts import is_german

if TYPE_CHECKING:
    from hassil.recognize import RecognizeResult

    from homeassistant.components.conversation import ConversationInput

SLOT_HOUSEHOLD: Final = "household"
SLOT_TOPIC: Final = "topic"
STATUS_SENTENCES: dict[str, list[str]] = {
    "critical": ["welche alarme sind [gerade] kritisch", "which (alarms|alerts) are critical"],
    "silenced": [
        "welche alarme sind [gerade] (stumm|stummgeschaltet)",
        "was ist [in vink] stummgeschaltet",
        "which (alarms|alerts) are (muted|silenced)",
    ],
    "maintenance": [
        "wie lange läuft die wartung [noch]",
        "how (long is left in maintenance|much maintenance time is left)",
    ],
    "delivery": [
        "sind alle meldungen [an vink] übertragen",
        "have all (reports|alarms) been sent [to vink]",
    ],
    "connection": ["ist vink erreichbar", "is vink (online|reachable)"],
    "last": [
        "wann gab es den letzten alarm",
        "wann war der letzte alarm",
        "when was the last alarm",
    ],
}

SLOT_DURATION: Final = "duration"
MAX_SPOKEN_ALARMS: Final = 5
# Longer texts are for reading
MAX_SPOKEN_TEXT: Final = 80

SENTENCES_ACTIVE_ALARMS: list[str] = [
    # German
    "gibt es [gerade|aktuell|derzeit] [irgendwelche|aktive|offene|neue] "
    "(alarme|störungen|probleme) [im haus|zu hause|daheim]",
    "gibt es [gerade|aktuell|derzeit] (einen alarm|eine störung|ein problem) "
    "[im haus|zu hause|daheim]",
    "(welche|wie viele) (alarme|störungen|probleme) gibt es [gerade|aktuell|derzeit]",
    "welche alarme sind [gerade|aktuell|derzeit] aktiv",
    "was ist [gerade|aktuell|derzeit] [im haus|zu hause|daheim] kaputt",
    "was stimmt [gerade|aktuell|derzeit] [im haus|zu hause|daheim] nicht",
    "ist [gerade|aktuell|derzeit] [im haus|zu hause|daheim] "
    "(etwas|irgendetwas|irgendwas|was) kaputt",
    # English
    "are there [currently] [any|new] (alarms|alerts|problems) [right now|at home|in the house]",
    "is there [currently] (an alarm|an alert|a problem) [right now|at home|in the house]",
    "(which|what) (alarms|alerts|problems) are (there|active|firing) [right now]",
    "how many (alarms|alerts|problems) are there [right now]",
    "what('s| is) (broken|wrong) [right now|at home|in the house]",
    "is (anything|something) (broken|wrong) [right now|at home|in the house]",
]

SENTENCES_START_MAINTENANCE: list[str] = [
    "[bitte] (starte|beginne) [die] wartung [für {duration}] in vink im {household}",
    "[please] start maintenance [for {duration}] in vink at {household}",
    # German
    "[bitte] (starte|start|beginne) [die|eine] wartung für {duration} in vink",
    "[bitte] (starte|start|beginne) [die|eine] wartung in vink [für {duration}]",
    "[bitte] (starte|start|beginne) in vink [für {duration}] [die|eine] wartung",
    "[bitte] (starte|start|beginne) in vink [die|eine] wartung für {duration}",
    "[bitte] (schalte|schalt) vink für {duration} (stumm|auf wartung)",
    # English
    "[please] (start|begin) [the|a] maintenance for {duration} in vink",
    "[please] (start|begin) [the|a] maintenance in vink [for {duration}]",
    "[please] (mute|silence) vink for {duration}",
]

SENTENCES_END_MAINTENANCE: list[str] = [
    "[bitte] (beende|stoppe) [die] wartung in vink im {household}",
    "[please] end maintenance in vink at {household}",
    # German
    "[bitte] (beende|stoppe|stopp) [die] wartung in vink",
    "[bitte] (beende|stoppe|stopp) in vink [die] wartung",
    # English
    "[please] (end|stop|finish) [the] maintenance in vink",
]

_PHRASES_DE: dict[str, str] = {
    "one_alarm_count": "Ein Alarm ist offen.",
    "one_critical_count": "Ein kritischer Alarm ist offen.",
    "alarms_count": "{count} Alarme sind offen.",
    "some_critical_count": "{count} Alarme sind offen, davon {critical} kritisch.",
    "muted_critical": "{count} Alarme sind stummgeschaltet, davon {critical} kritisch.",
    "one_muted_critical": "Ein kritischer Alarm ist stummgeschaltet.",
    "unconfirmed": "Der Alarmstand ist nicht bestätigt.",
    "choose": "Nenne bitte einen eindeutigen Haushalt, zum Beispiel im Ferienhaus.",
    "one_pending": "Eine Meldung wartet auf Vink.",
    "pending": "{count} Meldungen warten auf Vink.",
    "delivered": "Vink hat alle Meldungen übernommen.",
    "not_sent": "Vink hat die Übermittlung noch nicht bestätigt.",
    "remaining": "Die Wartung läuft noch {duration}.",
    "critical_muted": "Auch kritische Alarme sind stummgeschaltet.",
    "reachable_unconfirmed": "Vink ist erreichbar. Der Alarmstand ist nicht bestätigt.",
    "reachable": "Vink ist erreichbar.",
    "just_now": "Ja. Vink hat den Alarmstand gerade bestätigt.",
    "reachable_age": "Ja. Der letzte bestätigte Alarmstand ist {duration} alt.",
    "no_history": "Für diese Frage braucht Home Assistant in Vink Zugriff auf den Alarmverlauf.",
    "empty_history": "Im verfügbaren Verlauf der letzten 365 Tage finde ich keinen Alarm.",
    "last": "Der letzte Alarm begann {day} um {time} Uhr.",
    "today": "heute",
    "no_critical": "Es gibt keine offenen kritischen Alarme.",
    "no_muted": "Es ist kein Alarm stummgeschaltet.",
    "not_connected": "Vink ist gerade nicht verbunden.",
    "no_alarms": "Es gibt gerade keine Alarme.",
    "one_alarm": "Ein Alarm: {alarms}.",
    "one_critical": "Ein kritischer Alarm: {alarms}.",
    "alarms": "{count} Alarme: {alarms}.",
    "some_critical": "{count} Alarme, davon {critical} kritisch: {alarms}.",
    "one_silenced": " Einer ist stummgeschaltet.",
    "silenced": " {count} sind stummgeschaltet.",
    "and": " und ",
    "more": "{count} weitere",
    "started": "Die Wartung läuft für {duration}. Kritische Alarme meldet Vink weiter.",
    "ended": "Die Wartung ist beendet.",
    "not_running": "Es läuft gerade keine Wartung.",
    "how_long": "Wie lange, habe ich nicht verstanden. Sag zum Beispiel: für zwei Stunden.",
    "too_long": "So lange geht es nicht, eine Wartung dauert höchstens {duration}.",
    "no_access": "Der Schlüssel für Vink erlaubt das nicht.",
    "no_answer": "Vink antwortet gerade nicht.",
    "refused": "Vink lehnt das ab: {reason}",
}
_PHRASES_EN: dict[str, str] = {
    "one_alarm_count": "One alarm is open.",
    "one_critical_count": "One critical alarm is open.",
    "alarms_count": "{count} alarms are open.",
    "some_critical_count": "{count} alarms are open, including {critical} critical.",
    "muted_critical": "{count} alarms are silenced, including {critical} critical.",
    "one_muted_critical": "One critical alarm is silenced.",
    "unconfirmed": "The alarm status is unconfirmed.",
    "choose": "Please specify a single household, for example at Holiday Home.",
    "one_pending": "One report is waiting for Vink.",
    "pending": "{count} reports are waiting for Vink.",
    "delivered": "Vink has accepted all reports.",
    "not_sent": "Vink has yet to confirm the transfer.",
    "remaining": "Maintenance ends in {duration}.",
    "critical_muted": "Critical alarms are silenced too.",
    "reachable_unconfirmed": "Vink is online. The alarm status is unconfirmed.",
    "reachable": "Vink is online.",
    "just_now": "Yes. Vink just confirmed the alarm status.",
    "reachable_age": "Yes. The last confirmed status is {duration} old.",
    "no_history": "Allow Home Assistant to read the alarm history in Vink first.",
    "empty_history": "No alarms were found in the available history for the last 365 days.",
    "last": "The last alarm started {day} at {time}.",
    "today": "today",
    "no_critical": "There are no open critical alarms.",
    "no_muted": "No alarms are silenced.",
    "not_connected": "Vink is not connected right now.",
    "no_alarms": "There are no alarms right now.",
    "one_alarm": "One alarm: {alarms}.",
    "one_critical": "One critical alarm: {alarms}.",
    "alarms": "{count} alarms: {alarms}.",
    "some_critical": "{count} alarms, {critical} of them critical: {alarms}.",
    "one_silenced": " One is silenced.",
    "silenced": " {count} are silenced.",
    "and": " and ",
    "more": "{count} more",
    "started": "Maintenance is on for {duration}. Vink still reports critical alarms.",
    "ended": "Maintenance is over.",
    "not_running": "There is no maintenance right now.",
    "how_long": "I did not get how long. Say for example: for two hours.",
    "too_long": "That is too long, maintenance takes {duration} at most.",
    "no_access": "The key for Vink does not allow that.",
    "no_answer": "Vink does not answer right now.",
    "refused": "Vink refused: {reason}",
}

# What to say, and what went wrong if something did
type _Answer = tuple[str, intent.IntentResponseErrorCode | None]


def _phrases(language: str) -> dict[str, str]:
    """Return the answers in German or, for every other language, in English."""
    return _PHRASES_DE if is_german(language) else _PHRASES_EN


def _failed(speech: str) -> _Answer:
    return speech, intent.IntentResponseErrorCode.FAILED_TO_HANDLE


def _coordinators(hass: HomeAssistant) -> list[VinkCoordinator]:
    """Return the coordinators of all Vink instances that are set up."""
    entries: list[VinkConfigEntry] = hass.config_entries.async_loaded_entries(DOMAIN)
    return [entry.runtime_data.coordinator for entry in entries]


def _label(alarm: VinkAlarm) -> str:
    """Return title and text of an alarm, unless the text is too long to listen to."""
    text = alarm.text or ""
    if not text or len(text) > MAX_SPOKEN_TEXT or "\n" in text:
        return alarm.titel
    return f"{alarm.titel} ({text})"


def _spoken_list(alarms: Sequence[VinkAlarm], count: int, phrases: dict[str, str]) -> str:
    """Return the first few alarms as a list that sounds natural."""
    names = [_label(alarm) for alarm in alarms[:MAX_SPOKEN_ALARMS]]
    if more := count - len(names):
        names.append(phrases["more"].format(count=more))
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])}{phrases['and']}{names[-1]}"


def _alarm_summary(alarms: list[VinkAlarm], phrases: dict[str, str], *, details: bool) -> str:
    """Summarize alarms without speaking names from a restricted connection."""
    count = len(alarms)
    critical = sum(a.schwere == "critical" for a in alarms)
    if count == 1:
        key = "one_critical" if critical else "one_alarm"
    else:
        key = "some_critical" if critical else "alarms"
    if not details:
        return phrases[f"{key}_count"].format(count=count, critical=critical)
    alarms.sort(key=lambda alarm: SEVERITIES.index(alarm.schwere))
    return phrases[key].format(
        count=count, critical=critical, alarms=_spoken_list(alarms, count, phrases)
    )


def _muted(alarms: list[VinkAlarm], phrases: dict[str, str]) -> str:
    """Mention a silenced critical alarm explicitly."""
    critical = sum(a.schwere == "critical" for a in alarms)
    if critical:
        return phrases["muted_critical" if len(alarms) > 1 else "one_muted_critical"].format(
            count=len(alarms), critical=critical
        )
    return (
        phrases["one_silenced" if len(alarms) == 1 else "silenced"]
        .format(count=len(alarms))
        .strip()
    )


@callback
def async_say_alarms(hass: HomeAssistant, language: str) -> str:
    """Answer across installed instances without implying a partial all-clear."""
    phrases = _phrases(language)
    coordinators = _coordinators(hass)
    if not coordinators:
        return phrases["not_connected"]
    confirmed = [c for c in coordinators if c.confirmed]
    loud = [a for c in confirmed for a in c.data.alarms.laute]
    muted = [a for c in confirmed for a in c.data.alarms.alarme if a.stumm]
    parts = []
    if loud:
        parts.append(
            _alarm_summary(loud, phrases, details=all(c.allows("details") for c in confirmed))
        )
    if muted:
        parts.append(_muted(muted, phrases))
    if len(confirmed) < len(coordinators):
        parts.append(
            phrases[
                "no_answer"
                if any(not c.last_update_success for c in coordinators)
                else "unconfirmed"
            ]
        )
    return " ".join(parts) or phrases["no_alarms"]


def _target(hass: HomeAssistant, household: str | None) -> VinkCoordinator | None:
    """Match one household by Vink name or the local config entry title."""
    candidates = _coordinators(hass)
    if household:
        name = household.casefold().strip()
        candidates = [
            c
            for c in candidates
            if name == c.config_entry.title.casefold().strip()
            or (
                c.data_or_none
                and c.data.info.haushalt_name
                and c.data.info.haushalt_name.casefold().strip() == name
            )
        ]
    return candidates[0] if len(candidates) == 1 else None


def _api_failure(err: VinkApiError, phrases: dict[str, str]) -> _Answer:
    if isinstance(err, VinkAuthError):
        return _failed(phrases["no_access"])
    if isinstance(err, VinkConnectionError):
        return _failed(phrases["no_answer"])
    return _failed(phrases["refused"].format(reason=err.message))


async def _async_status(
    hass: HomeAssistant, topic: str, language: str, household: str | None
) -> _Answer:
    """Answer a specific status question about one instance."""
    phrases = _phrases(language)
    if (coord := _target(hass, household)) is None:
        return _failed(phrases["choose" if _coordinators(hass) else "not_connected"])
    if topic == "delivery":
        if not coord.allows("melden"):
            return _failed(phrases["no_access"])
        reporter = coord.config_entry.runtime_data.reporter
        if n := reporter.pending_count:
            return phrases["one_pending" if n == 1 else "pending"].format(count=n), None
        return phrases["delivered" if reporter.up_to_date else "not_sent"], None
    if topic == "connection":
        await coord.async_refresh()
    if not coord.last_update_success:
        return _failed(phrases["no_answer"])
    if topic == "maintenance":
        if (maintenance := coord.maintenance) is None:
            return phrases["not_running"], None
        left = timedelta(minutes=max(1, whole_minutes(maintenance.until - dt_util.utcnow())))
        speech = phrases["remaining"].format(duration=say_duration(left, language))
        if maintenance.auch_kritisches:
            speech += " " + phrases["critical_muted"]
        return speech, None
    if not coord.confirmed:
        return phrases["reachable_unconfirmed" if topic == "connection" else "unconfirmed"], None
    alarms = coord.data.alarms
    if topic == "connection":
        timestamp = alarms.zahlen.confirmed_at
        if not timestamp:
            return phrases["reachable"], None
        minutes = int((dt_util.utcnow() - timestamp).total_seconds() // 60)
        if minutes <= 0:
            return phrases["just_now"], None
        return phrases["reachable_age"].format(
            duration=say_duration(timedelta(minutes=minutes), language)
        ), None
    if topic == "last":
        if not coord.allows("verlauf"):
            return _failed(phrases["no_history"])
        try:
            history = await coord.client.async_get_alarms("alle", MAX_DAYS)
        except VinkApiError as err:
            return _api_failure(err, phrases)
        if not history.zahlen.gilt:
            return phrases["unconfirmed"], None
        if not history.alarme:
            return phrases["empty_history"], None
        last = dt_util.as_local(max(a.started_at for a in history.alarme))
        day = (
            phrases["today"]
            if last.date() == dt_util.now().date()
            else last.strftime("%d.%m.%Y" if is_german(language) else "%Y-%m-%d")
        )
        return phrases["last"].format(day=day, time=last.strftime("%H:%M")), None

    if topic == "critical":
        matches = [a for a in alarms.alarme if a.schwere == "critical"]
    else:
        matches = [a for a in alarms.alarme if a.stumm]
    if not matches:
        return phrases["no_critical" if topic == "critical" else "no_muted"], None
    muted = [a for a in matches if a.stumm]
    if topic == "silenced" and not coord.allows("details"):
        return _muted(matches, phrases), None
    summary = _alarm_summary(matches, phrases, details=coord.allows("details"))
    if muted:
        summary += " " + _muted(muted, phrases)
    return summary, None


async def _async_maintenance[T](
    hass: HomeAssistant,
    phrases: dict[str, str],
    household: str | None,
    ask: Callable[[VinkCoordinator], Coroutine[Any, Any, T]],
    reply: Callable[[T], str],
) -> _Answer:
    """Never fan out a maintenance command to several households."""
    if (coordinator := _target(hass, household)) is None:
        return _failed(phrases["choose" if _coordinators(hass) else "not_connected"])
    if not coordinator.allows("wartung"):
        return _failed(phrases["no_access"])
    try:
        result = await ask(coordinator)
    except VinkApiError as err:
        return _api_failure(err, phrases)
    await coordinator.async_refresh_alarms()
    return reply(result), None


async def async_start_maintenance_by_speech(
    hass: HomeAssistant, spoken: str | None, language: str, household: str | None = None
) -> _Answer:
    """Start a maintenance for as long as someone said, or for the usual time."""
    phrases = _phrases(language)
    duration = parse_duration(spoken) if spoken else None
    if spoken and duration is None:
        return _failed(phrases["how_long"])
    if duration is not None and duration > MAX_MAINTENANCE:
        limit = say_duration(MAX_MAINTENANCE, language)
        return _failed(phrases["too_long"].format(duration=limit))

    async def _start(coordinator: VinkCoordinator) -> int:
        minutes: int = (
            whole_minutes(duration)
            if duration is not None
            else coordinator.config_entry.options.get(
                CONF_MAINTENANCE_MINUTES, DEFAULT_MAINTENANCE_MINUTES
            )
        )
        await coordinator.client.async_start_maintenance(minutes)
        return minutes

    return await _async_maintenance(
        hass,
        phrases,
        household,
        _start,
        lambda minutes: phrases["started"].format(
            duration=say_duration(timedelta(minutes=minutes), language)
        ),
    )


async def async_end_maintenance_by_speech(
    hass: HomeAssistant, language: str, household: str | None = None
) -> _Answer:
    """End the maintenance."""
    phrases = _phrases(language)
    return await _async_maintenance(
        hass,
        phrases,
        household,
        lambda coordinator: coordinator.client.async_end_maintenance(),
        lambda ended: phrases["ended" if ended else "not_running"],
    )


async def async_setup_intents(hass: HomeAssistant) -> None:
    """Register Vink Assist intent handlers."""
    intent.async_register(hass, VinkActiveAlarmsIntentHandler())
    intent.async_register(hass, VinkStatusIntentHandler())
    intent.async_register(hass, VinkStartMaintenanceIntentHandler())
    intent.async_register(hass, VinkEndMaintenanceIntentHandler())


def _respond(intent_obj: intent.Intent, answer: _Answer) -> intent.IntentResponse:
    """Return the response for an answer."""
    speech, error = answer
    response = intent_obj.create_response()
    if error is not None:
        response.async_set_error(error, speech)
    else:
        response.async_set_speech(speech)
    return response


class VinkActiveAlarmsIntentHandler(intent.IntentHandler):
    """Handle 'Are there any alarms?'."""

    intent_type = INTENT_ACTIVE_ALARMS
    description = "Answers which alarms are active in Vink, what is broken or wrong in the house"

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        """Return the active alarms."""
        speech = async_say_alarms(intent_obj.hass, intent_obj.language)
        response = _respond(intent_obj, (speech, None))
        response.response_type = intent.IntentResponseType.QUERY_ANSWER
        return response


class VinkStatusIntentHandler(intent.IntentHandler):
    """Answer questions about alarms, deliveries and availability."""

    intent_type = INTENT_STATUS
    description = "Query critical or silenced alerts, maintenance time, delivery, connection or the latest alarm"

    @property
    def slot_schema(self) -> dict[vol.Marker, object]:
        """Select a question and optionally a household."""
        return {
            vol.Required(SLOT_TOPIC): vol.In(STATUS_SENTENCES),
            vol.Optional(SLOT_HOUSEHOLD): intent.non_empty_string,
        }

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        """Read only the requested status."""
        slots = self.async_validate_slots(intent_obj.slots)
        answer = await _async_status(
            intent_obj.hass,
            slots[SLOT_TOPIC]["value"],
            intent_obj.language,
            slots[SLOT_HOUSEHOLD]["value"] if SLOT_HOUSEHOLD in slots else None,
        )
        response = _respond(intent_obj, answer)
        if answer[1] is None:
            response.response_type = intent.IntentResponseType.QUERY_ANSWER
        return response


class VinkStartMaintenanceIntentHandler(intent.IntentHandler):
    """Handle 'Start maintenance for two hours in Vink'."""

    intent_type = INTENT_START_MAINTENANCE
    description = "Starts maintenance in Vink, which silences all alarms but critical ones"

    @property
    def slot_schema(self) -> dict[vol.Marker, object]:
        """Return the slots this intent takes."""
        return {
            vol.Optional(SLOT_HOUSEHOLD): intent.non_empty_string,
            vol.Optional(
                SLOT_DURATION, description="How long, like '2 hours' or '90 minutes'"
            ): intent.non_empty_string,
        }

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        """Start the maintenance."""
        slots = self.async_validate_slots(intent_obj.slots)
        spoken = slots[SLOT_DURATION]["value"] if SLOT_DURATION in slots else None
        return _respond(
            intent_obj,
            await async_start_maintenance_by_speech(
                intent_obj.hass,
                spoken,
                intent_obj.language,
                slots[SLOT_HOUSEHOLD]["value"] if SLOT_HOUSEHOLD in slots else None,
            ),
        )


class VinkEndMaintenanceIntentHandler(intent.IntentHandler):
    """Handle 'End maintenance in Vink'."""

    intent_type = INTENT_END_MAINTENANCE
    description = "Ends maintenance in Vink"

    @property
    def slot_schema(self) -> dict[vol.Marker, object]:
        """Allow choosing a household."""
        return {vol.Optional(SLOT_HOUSEHOLD): intent.non_empty_string}

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        """End the maintenance."""
        slots = self.async_validate_slots(intent_obj.slots)
        return _respond(
            intent_obj,
            await async_end_maintenance_by_speech(
                intent_obj.hass,
                intent_obj.language,
                slots[SLOT_HOUSEHOLD]["value"] if SLOT_HOUSEHOLD in slots else None,
            ),
        )


@callback
def async_register_assist_sentences(hass: HomeAssistant) -> CALLBACK_TYPE | None:
    """Teach the built-in conversation agent the German and English sentences."""
    if "conversation" not in hass.config.components:
        return None
    from homeassistant.components.conversation import (  # noqa: PLC0415
        get_agent_manager,
    )

    async def _handle_alarms(user_input: ConversationInput, _result: RecognizeResult) -> str:
        return async_say_alarms(hass, user_input.language)

    def _household(result: RecognizeResult) -> str | None:
        slot = result.entities.get(SLOT_HOUSEHOLD)
        return str(slot.value) if slot else None

    def _status_handler(
        topic: str,
    ) -> Callable[[ConversationInput, RecognizeResult], Coroutine[Any, Any, str]]:
        async def _answer(user_input: ConversationInput, result: RecognizeResult) -> str:
            speech, _ = await _async_status(hass, topic, user_input.language, _household(result))
            return speech

        return _answer

    async def _handle_start(user_input: ConversationInput, result: RecognizeResult) -> str:
        spoken = result.entities.get(SLOT_DURATION)
        speech, _ = await async_start_maintenance_by_speech(
            hass,
            str(spoken.value) if spoken is not None else None,
            user_input.language,
            _household(result),
        )
        return speech

    async def _handle_end(user_input: ConversationInput, result: RecognizeResult) -> str:
        speech, _ = await async_end_maintenance_by_speech(
            hass, user_input.language, _household(result)
        )
        return speech

    manager = get_agent_manager(hass)
    unregister = [
        manager.register_trigger(SENTENCES_ACTIVE_ALARMS, _handle_alarms),
        manager.register_trigger(SENTENCES_START_MAINTENANCE, _handle_start),
        manager.register_trigger(SENTENCES_END_MAINTENANCE, _handle_end),
    ]

    for topic, sentences in STATUS_SENTENCES.items():
        unregister.append(
            manager.register_trigger(
                [sentence + " [im {household}|at {household}]" for sentence in sentences],
                _status_handler(topic),
            )
        )

    @callback
    def _unregister() -> None:
        for unsubscribe in unregister:
            unsubscribe()

    return _unregister
