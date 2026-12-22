"""Assist intent handlers and built-in sentences for Vink."""

from collections.abc import Callable, Coroutine, Sequence
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Final

import probatio as vol

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import intent

from .api import VinkApiError, VinkAuthError, VinkConnectionError
from .const import (
    CONF_MAINTENANCE_MINUTES,
    DEFAULT_MAINTENANCE_MINUTES,
    DOMAIN,
    INTENT_ACTIVE_ALARMS,
    INTENT_END_MAINTENANCE,
    INTENT_START_MAINTENANCE,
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
    # German
    "[bitte] (beende|stoppe|stopp) [die] wartung in vink",
    "[bitte] (beende|stoppe|stopp) in vink [die] wartung",
    # English
    "[please] (end|stop|finish) [the] maintenance in vink",
]

_PHRASES_DE: dict[str, str] = {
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


@callback
def async_say_alarms(hass: HomeAssistant, language: str) -> str:
    """Answer which alarms there are, the worst ones first."""
    phrases = _phrases(language)
    coordinators = _coordinators(hass)
    if not coordinators:
        return phrases["not_connected"]

    answering = [item for item in coordinators if item.last_update_success]
    counts = [item.data.alarms.zahlen for item in answering]
    loud = sum(count.laut for count in counts)
    if not loud and len(answering) < len(coordinators):
        # Nobody must believe that everything is fine
        return phrases["no_answer"]

    silenced = sum(count.stumm for count in counts)
    muted = ""
    if silenced:
        key = "one_silenced" if silenced == 1 else "silenced"
        muted = phrases[key].format(count=silenced)
    if not loud:
        return phrases["no_alarms"] + muted

    alarms = [alarm for item in answering for alarm in item.data.alarms.laute]
    alarms.sort(key=lambda alarm: SEVERITIES.index(alarm.schwere))
    critical = sum(count.kritisch for count in counts)
    if loud == 1:
        key = "one_critical" if critical else "one_alarm"
    else:
        key = "some_critical" if critical else "alarms"
    return (
        phrases[key].format(
            count=loud, critical=critical, alarms=_spoken_list(alarms, loud, phrases)
        )
        + muted
    )


async def _async_ask_all[T](
    hass: HomeAssistant,
    phrases: dict[str, str],
    ask: Callable[[VinkCoordinator], Coroutine[Any, Any, T]],
) -> tuple[list[T], _Answer | None]:
    """Ask every Vink for something, and return the results or what went wrong."""
    coordinators = _coordinators(hass)
    if not coordinators:
        return [], _failed(phrases["not_connected"])
    results = []
    for coordinator in coordinators:
        try:
            results.append(await ask(coordinator))
        except VinkApiError as err:
            if isinstance(err, VinkAuthError):
                return [], _failed(phrases["no_access"])
            if isinstance(err, VinkConnectionError):
                return [], _failed(phrases["no_answer"])
            return [], _failed(phrases["refused"].format(reason=err.message))
        await coordinator.async_refresh_alarms()
    return results, None


async def async_start_maintenance_by_speech(
    hass: HomeAssistant, spoken: str | None, language: str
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

    results, problem = await _async_ask_all(hass, phrases, _start)
    if problem is not None:
        return problem
    how_long = say_duration(timedelta(minutes=min(results)), language)
    return phrases["started"].format(duration=how_long), None


async def async_end_maintenance_by_speech(hass: HomeAssistant, language: str) -> _Answer:
    """End the maintenance."""
    phrases = _phrases(language)
    results, problem = await _async_ask_all(
        hass, phrases, lambda coordinator: coordinator.client.async_end_maintenance()
    )
    if problem is not None:
        return problem
    return phrases["ended" if any(results) else "not_running"], None


async def async_setup_intents(hass: HomeAssistant) -> None:
    """Register Vink Assist intent handlers."""
    intent.async_register(hass, VinkActiveAlarmsIntentHandler())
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


class VinkStartMaintenanceIntentHandler(intent.IntentHandler):
    """Handle 'Start maintenance for two hours in Vink'."""

    intent_type = INTENT_START_MAINTENANCE
    description = "Starts maintenance in Vink, which silences all alarms but critical ones"

    @property
    def slot_schema(self) -> dict[vol.Marker, object]:
        """Return the slots this intent takes."""
        return {
            vol.Optional(
                SLOT_DURATION, description="How long, like '2 hours' or '90 minutes'"
            ): intent.non_empty_string
        }

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        """Start the maintenance."""
        slots = self.async_validate_slots(intent_obj.slots)
        spoken = slots[SLOT_DURATION]["value"] if SLOT_DURATION in slots else None
        return _respond(
            intent_obj,
            await async_start_maintenance_by_speech(intent_obj.hass, spoken, intent_obj.language),
        )


class VinkEndMaintenanceIntentHandler(intent.IntentHandler):
    """Handle 'End maintenance in Vink'."""

    intent_type = INTENT_END_MAINTENANCE
    description = "Ends maintenance in Vink"

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        """End the maintenance."""
        return _respond(
            intent_obj, await async_end_maintenance_by_speech(intent_obj.hass, intent_obj.language)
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

    async def _handle_start(user_input: ConversationInput, result: RecognizeResult) -> str:
        spoken = result.entities.get(SLOT_DURATION)
        speech, _ = await async_start_maintenance_by_speech(
            hass, str(spoken.value) if spoken is not None else None, user_input.language
        )
        return speech

    async def _handle_end(user_input: ConversationInput, _result: RecognizeResult) -> str:
        speech, _ = await async_end_maintenance_by_speech(hass, user_input.language)
        return speech

    manager = get_agent_manager(hass)
    unregister = [
        manager.register_trigger(SENTENCES_ACTIVE_ALARMS, _handle_alarms),
        manager.register_trigger(SENTENCES_START_MAINTENANCE, _handle_start),
        manager.register_trigger(SENTENCES_END_MAINTENANCE, _handle_end),
    ]

    @callback
    def _unregister() -> None:
        for unsubscribe in unregister:
            unsubscribe()

    return _unregister
