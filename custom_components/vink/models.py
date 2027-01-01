"""Typed data models for the Vink API v1.

Field names are those of the API, so ``to_dict`` returns what Vink sent.
"""

from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any


def _str(value: Any) -> str | None:
    """Return a non-empty string or None."""
    return str(value) if value is not None and value != "" else None


def _time(value: str) -> datetime:
    """Return a point in time, which is in UTC unless it says otherwise."""
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class VinkModel:
    """Base for everything that ends up in an action response."""

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dict."""
        return asdict(self)


@dataclass(frozen=True, slots=True)
class VinkFeatures(VinkModel):
    """What is set up on the server, from GET /api/v1/info."""

    alertmanager: bool
    regeln: bool
    messwerte: bool
    web_push: bool
    ersatzweg: bool
    oidc: bool
    pleje: bool
    home_assistant: bool

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VinkFeatures:
        """Parse feature flags from API payload."""
        return cls(
            alertmanager=bool(data.get("alertmanager", False)),
            regeln=bool(data.get("regeln", False)),
            messwerte=bool(data.get("messwerte", False)),
            web_push=bool(data.get("web_push", False)),
            ersatzweg=bool(data.get("ersatzweg", False)),
            oidc=bool(data.get("oidc", False)),
            pleje=bool(data.get("pleje", False)),
            home_assistant=bool(data.get("home_assistant", False)),
        )


@dataclass(frozen=True, slots=True)
class VinkInfo:
    """Instance metadata from GET /api/v1/info."""

    version: str
    instanz_id: str
    haushalt_name: str | None
    link: str | None
    # What the API key may do
    bereich: str | None
    funktionen: VinkFeatures
    freigaben: dict[str, bool] | None

    def allows(self, permission: str) -> bool:
        """Full household keys predate individual permissions."""
        return self.bereich == "haushalt" and (
            self.freigaben is None or self.freigaben.get(permission) is True
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VinkInfo:
        """Parse instance info from API payload."""
        return cls(
            version=str(data["version"]),
            instanz_id=str(data["instanz_id"]),
            haushalt_name=_str(data.get("haushalt_name")),
            link=_str(data.get("link")),
            bereich=_str(data.get("bereich")),
            freigaben=(
                {key: value is True for key, value in data["freigaben"].items()}
                if "freigaben" in data
                else None
            ),
            funktionen=VinkFeatures.from_dict(data.get("funktionen") or {}),
        )


@dataclass(frozen=True, slots=True)
class VinkCounts(VinkModel):
    """Number of alarms that are firing right now."""

    alle: int
    laut: int
    kritisch: int
    warnung: int
    info: int
    stumm: int
    gilt: bool
    stand_um: str | None

    @property
    def confirmed_at(self) -> datetime | None:
        """Return the last confirmed snapshot, even during a source outage."""
        return _time(self.stand_um) if self.stand_um else None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VinkCounts:
        """Parse the alarm counters."""
        if stamp := _str(data.get("stand_um")):
            _time(stamp)
        return cls(
            gilt=data.get("gilt") is True,
            stand_um=_str(data.get("stand_um")),
            alle=int(data["alle"]),
            laut=int(data["laut"]),
            kritisch=int(data["kritisch"]),
            warnung=int(data["warnung"]),
            info=int(data["info"]),
            stumm=int(data["stumm"]),
        )


@dataclass(frozen=True, slots=True)
class VinkAlarm(VinkModel):
    """An alarm Vink knows about."""

    id: int
    name: str
    titel: str
    text: str | None
    schwere: str
    zustand: str
    stumm: bool
    beginn: str
    ende: str | None
    labels: dict[str, str]
    von_dir: bool
    link: str | None
    pfad: str | None

    @property
    def started_at(self) -> datetime:
        """Return the start in the time zone the server supplied."""
        return _time(self.beginn)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VinkAlarm:
        """Parse an alarm from API payload."""
        _time(str(data["beginn"]))
        return cls(
            id=int(data["id"]),
            name=str(data["name"]),
            titel=str(data["titel"]),
            text=_str(data.get("text")),
            schwere=str(data["schwere"]),
            zustand=str(data["zustand"]),
            stumm=bool(data.get("stumm", False)),
            beginn=str(data["beginn"]),
            ende=_str(data.get("ende")),
            labels={str(key): str(value) for key, value in (data.get("labels") or {}).items()},
            von_dir=bool(data.get("von_dir", False)),
            link=_str(data.get("link")),
            pfad=_str(data.get("pfad")),
        )


@dataclass(frozen=True, slots=True)
class VinkAlarms(VinkModel):
    """Response from GET /api/v1/alarme, loud alarms first, then by severity."""

    jetzt: str | None
    zahlen: VinkCounts
    alarme: list[VinkAlarm]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VinkAlarms:
        """Parse the list of alarms."""
        return cls(
            jetzt=_str(data.get("jetzt")),
            zahlen=VinkCounts.from_dict(data["zahlen"]),
            alarme=[VinkAlarm.from_dict(alarm) for alarm in data["alarme"]],
        )

    @property
    def silenced_critical(self) -> int:
        """Count critical incidents which have stopped notifying."""
        return sum(a.stumm and a.schwere == "critical" for a in self.alarme)

    @property
    def oldest(self) -> datetime | None:
        """Include open incidents even during maintenance."""
        return min((a.started_at for a in self.alarme), default=None)

    @property
    def laute(self) -> list[VinkAlarm]:
        """Return the alarms that are not silenced."""
        return [alarm for alarm in self.alarme if not alarm.stumm]


@dataclass(frozen=True, slots=True)
class VinkMaintenance(VinkModel):
    """The maintenance that is running."""

    bis: str
    anlass: str | None
    auch_kritisches: bool

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VinkMaintenance:
        """Parse a maintenance, whose end has to be a point in time."""
        maintenance = cls(
            bis=str(data["bis"]),
            anlass=_str(data.get("anlass")),
            auch_kritisches=bool(data.get("auch_kritisches", False)),
        )
        _time(maintenance.bis)
        return maintenance

    @property
    def until(self) -> datetime:
        """Return when the maintenance ends."""
        return _time(self.bis)


@dataclass(frozen=True, slots=True)
class VinkSilence(VinkModel):
    """A silence that is running or planned."""

    id: str
    titel: str | None
    von: str | None
    bis: str | None
    geplant: bool
    wartung: bool
    wer: str | None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VinkSilence:
        """Parse a silence."""
        if stamp := _str(data.get("bis")):
            _time(stamp)
        return cls(
            id=str(data["id"]),
            titel=_str(data.get("titel")),
            von=_str(data.get("von")),
            bis=_str(data.get("bis")),
            geplant=bool(data.get("geplant", False)),
            wartung=bool(data.get("wartung", False)),
            wer=_str(data.get("wer")),
        )


@dataclass(frozen=True, slots=True)
class VinkSilences(VinkModel):
    """Response from GET /api/v1/stumm."""

    wartung: VinkMaintenance | None
    stumm: list[VinkSilence]

    def next_end(self, now: datetime) -> datetime | None:
        """Return the next end of an individual or group silence, excluding maintenance."""
        return min(
            (
                end
                for item in self.stumm
                if item.bis and not item.wartung and (end := _time(item.bis)) > now
            ),
            default=None,
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VinkSilences:
        """Parse the silences."""
        maintenance = data.get("wartung")
        return cls(
            wartung=VinkMaintenance.from_dict(maintenance) if maintenance else None,
            stumm=[VinkSilence.from_dict(silence) for silence in data["stumm"]],
        )


@dataclass(frozen=True, slots=True)
class VinkReportResult(VinkModel):
    """Response from PUT /api/v1/alarme."""

    feuernd: int
    neu: int
    behoben: int

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VinkReportResult:
        """Parse what a report has changed."""
        return cls(feuernd=int(data["feuernd"]), neu=int(data["neu"]), behoben=int(data["behoben"]))


@dataclass(frozen=True, slots=True)
class VinkSilenceResult(VinkModel):
    """Response from POST /api/v1/stumm."""

    id: str
    bis: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VinkSilenceResult:
        """Parse the new silence."""
        return cls(id=str(data["id"]), bis=str(data["bis"]))


@dataclass(frozen=True, slots=True)
class VinkConnectResult:
    """Response from POST /api/v1/verbund."""

    # Whether the other app knows Vink now as well
    gegenseitig: bool
    # Why it does not, unknown to servers that do not tell
    grund: str | None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VinkConnectResult:
        """Parse what became of a new connection."""
        reason = data.get("grund")
        return cls(
            gegenseitig=data.get("gegenseitig") is True,
            grund=reason.strip() or None if isinstance(reason, str) else None,
        )


@dataclass(frozen=True, slots=True)
class VinkSseEvent:
    """Single Server-Sent Event from GET /api/v1/ereignisse."""

    event_type: str
    data: dict[str, Any]
