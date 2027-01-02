"""Domain types. Everything stored in the ledger or the register is one of these."""

from __future__ import annotations

import itertools
import math
from datetime import UTC, datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# A harm class is one the risk function has defined (`HarmClassDef`); these
# three are defined from the start (DESIGN 5.2).
HarmClass = str
Origin = Literal["endogenous", "exogenous"]
# "probability" is the one factor of a driver; the others belong to risks.
Factor = Literal["frequency", "vulnerability", "magnitude", "probability"]


def _in_utc(value: datetime | None) -> datetime | None:
    """A date given without a time zone is taken as UTC."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


class Model(BaseModel):
    # No field the register keeps may be unknown, and no number may be NaN or
    # infinite: Python's JSON reads both, and either would pass every check
    # written as a comparison and then poison whatever it is added to.
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class AletheiaError(Exception):
    """An error a caller can act on. `code` is one of the codes in TOOLS.md."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# --- beliefs -----------------------------------------------------------------


class Range(Model):
    """A calibrated range: the estimator is `confidence` sure the value lies
    between `low` and `high`."""

    low: float
    high: float
    most_likely: float | None = None
    confidence: float = Field(default=0.9, gt=0.0, lt=1.0)

    @model_validator(mode="after")
    def _ordered(self) -> Range:
        if not self.low < self.high:
            raise ValueError("low must be less than high")
        if self.most_likely is not None and not self.low <= self.most_likely <= self.high:
            raise ValueError("most_likely must lie between low and high")
        return self


class GammaBelief(Model):
    """Belief about an event rate (events per year): Gamma(shape, rate)."""

    shape: float = Field(gt=0)
    rate: float = Field(gt=0)


class BetaBelief(Model):
    """Belief about a probability: Beta(a, b)."""

    a: float = Field(gt=0)
    b: float = Field(gt=0)


class LogNormalBelief(Model):
    """Belief about loss per event. log(loss) ~ Normal(m, sigma2), where the
    centre m is itself uncertain: m ~ Normal(mu, tau2). sigma2 is fixed by the
    estimator's range; evidence narrows tau2."""

    mu: float
    tau2: float = Field(gt=0)
    sigma2: float = Field(gt=0)


class Beliefs(Model):
    frequency: GammaBelief
    vulnerability: BetaBelief | None = None
    magnitude: LogNormalBelief | None = None


class Evidence(Model):
    """One piece of evidence bearing on one factor of one risk.

    Observed evidence is data the engine can use directly. Judged evidence is
    someone's reading of what a piece of information means, given either as
    the observations it is worth (`observations`) or as a likelihood ratio:
    the information is `likelihood_ratio` times as probable if the factor is
    at or above `threshold` as if it is below. `weight` scales how far a
    judgement moves the estimate."""

    id: str
    factor: Factor
    kind: Literal["observed", "judged"] = "observed"
    observations: dict[str, Any] = {}
    likelihood_ratio: float | None = None
    threshold: float | None = None
    weight: float = 1.0
    # What the observation was scaled by to describe the risk without its
    # recorded controls: a quiet year behind a control that halves the rate is
    # worth half a year of evidence about the rate itself.
    scale: float = 1.0
    # For tests of a control: the band each condition linked to it was
    # measured in when they were run, by condition id.
    in_bands: dict[str, str] = {}
    reasoning: str = ""
    # For an observation of a driver in one calendar year: which year. These
    # are the record of when the driver was present (driverrecord.py).
    year: int | None = None
    auto_applied: bool = False
    job_id: str | None = None
    summary: str
    source_ref: str | None = None
    derived_from: str | None = None
    submitted_by: str
    recorded_at: datetime


# --- register ----------------------------------------------------------------


class Scope(Model):
    id: str
    name: str
    parent_id: str | None
    owner: str


class HarmClassDef(Model):
    """A kind of harm that is not priced: what an intangible risk does, and
    what a scope's intangible limits are held for. The risk function defines
    them; three are defined from the start."""

    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")
    name: str = Field(min_length=1)
    description: str = ""
    # Whether harm of this kind usually cannot be undone: the default for a
    # new risk in the class that does not say.
    irreversible: bool = False
    status: Literal["active", "retired"] = "active"


DEFAULT_HARM_CLASSES: tuple[HarmClassDef, ...] = (
    HarmClassDef(
        id="life_and_safety",
        name="Life and safety",
        description="Death or serious injury to employees, customers, or the public.",
    ),
    HarmClassDef(
        id="licence_to_operate",
        name="Licence to operate",
        description=(
            "Loss or suspension of a licence, certification, or regulatory "
            "permission the business cannot run without."
        ),
    ),
    HarmClassDef(
        id="integrity",
        name="Integrity",
        description=(
            "A serious legal or ethical breach by the company itself, such as fraud, "
            "corruption, or deliberate deception of customers or regulators."
        ),
    ),
)


class _OddsLink(Model):
    """Something that multiplies a driver's or a condition's odds, and the
    ways its strength may be said (DESIGN 10.12): as the multiplier, as the
    chance with it and the chance without, whose odds the multiplier is the
    ratio of, or with a range on the multiplier for how sure it is. What was
    said is kept as said."""

    driver_id: str
    odds_multiplier: float | None = Field(default=None, gt=0)
    chance_with: float | None = Field(default=None, gt=0, lt=1)
    chance_without: float | None = Field(default=None, gt=0, lt=1)
    # Drawn once for a simulated future, around the multiplier above.
    multiplier_range: Range | None = None

    @model_validator(mode="after")
    def _strength(self) -> Self:
        stated = None
        if (self.chance_with is None) != (self.chance_without is None):
            raise ValueError("give chance_with and chance_without together")
        if self.chance_with is not None and self.chance_without is not None:
            stated = (self.chance_with / (1 - self.chance_with)) / (
                self.chance_without / (1 - self.chance_without)
            )
        self.odds_multiplier = _strength(
            self.odds_multiplier, stated, self.multiplier_range, "odds_multiplier", "chances"
        )
        if self.odds_multiplier is None:
            raise ValueError(
                "give an odds_multiplier, chance_with and chance_without, or a multiplier_range"
            )
        return self

    def as_said(self) -> dict:
        """The figures it was given as, beside the multiplier, for a view."""
        return self.model_dump(
            exclude_none=True, include={"chance_with", "chance_without", "multiplier_range"}
        )


class DriverInfluence(_OddsLink):
    """Another driver that makes this one more (or less) likely: when it is
    present in a year, this driver's odds are multiplied. Said as two
    chances, they are the chance of this driver in a year the other is
    present, and in a year it is not."""


def _strength(
    given: float | None, stated: float | None, around: Range | None, name: str, pair: str
) -> float | None:
    """A link's multiplier from however it was said: given outright, as two
    figures whose ratio it is, or as the middle of a range on it."""
    if given is not None and stated is not None and abs(math.log(given / stated)) > 0.01:
        raise ValueError(f"the {name} and the two {pair} disagree: give one of them")
    value = given if given is not None else stated
    if around is not None:
        if around.low <= 0:
            raise ValueError("a multiplier_range is of multipliers, above 0")
        if value is None:
            value = math.sqrt(around.low * around.high)
        elif not around.low <= value <= around.high:
            raise ValueError(f"the multiplier_range does not contain the {name} ({value:g})")
    return value


class DriverYear(Model):
    """The driver's yearly chance from a later year on."""

    from_year: int = Field(ge=2, le=50)
    probability: float = Field(gt=0.0, lt=1.0)


def _a_chance(r: Range | None) -> None:
    if r is not None and not 0 <= r.low < r.high <= 1:
        raise ValueError("stays_range is a range of chances, between 0 and 1")


class Driver(Model):
    """A shared uncertain condition: a recession, a regional outage, a change
    in the law. In any simulated year it is either present or not, and risks
    linked to it become more (or less) frequent when it is present.

    Its probability is either a fixed number, or a belief: a prior fitted to a
    stated range and updated by evidence, as a risk's factors are. The belief
    is about the driver's own likelihood in a year when none of the drivers
    that influence it is present."""

    id: str
    name: str
    description: str = ""
    probability: float | None = Field(default=None, ge=0.0, le=1.0)
    range: Range | None = None
    prior: BetaBelief | None = None
    evidence: list[Evidence] = []
    influenced_by: list[DriverInfluence] = []
    # A condition that, once present, stays: a technology that now exists, a
    # law that has passed. Its probability is then the chance of it arriving
    # in a year in which it has not yet. This changes nothing about the next
    # 12 months; it changes what several years add up to.
    persistent: bool = False
    # A condition that tends to last without being permanent: a recession, a
    # supplier in distress (DESIGN 10.12). Where it was present in a year,
    # this is the chance it is held over into the next whatever else happens;
    # otherwise the next year is drawn as any year is. A number, or a range
    # held as a belief, drawn once for a simulated future and kept for all
    # its years. Like `persistent`, it changes nothing about the next 12
    # months.
    stays: float | None = Field(default=None, gt=0.0, lt=1.0)
    stays_range: Range | None = None
    # Where the driver being present is one incident (an outage, a strike):
    # how long it lasts, in hours, as a range. Each risk it strikes may then
    # say what an hour of it costs, and all their losses in a simulated year
    # follow from the one length (DESIGN 10.12).
    lasts_hours: Range | None = None
    # How the yearly chance changes over the years ahead, for a condition that
    # is unlikely now and likelier later. The probability or range above is
    # the chance in the next 12 months; each entry here is the yearly chance
    # from that year on, as believed when it was stated. Evidence on the
    # driver moves the later years with the first.
    later: list[DriverYear] = []
    # Whose range the belief rests on, and since when, so that what is then
    # observed of the driver can be scored against it.
    estimated_by: str = ""
    estimated_at: datetime | None = None
    # Where the driver is a third party's failure (DESIGN 10.12): the third
    # party, by its id in Pallas's register; which failure; and what counts
    # as one, in the company's own terms (an outage longer than it can bear,
    # not any outage), since that is what the probability is the chance of.
    third_party: str | None = None
    event: Literal["outage", "breach", "insolvency"] | None = None
    tolerance: str = ""

    @model_validator(mode="after")
    def _later_in_order(self) -> Driver:
        years = [x.from_year for x in self.later]
        if years != sorted(set(years)):
            raise ValueError("later years must be in order, each given once")
        if self.stays is not None and self.stays_range is not None:
            raise ValueError("give stays as a number or as stays_range, one of them")
        if self.persistent and (self.stays is not None or self.stays_range is not None):
            raise ValueError("a persistent driver always stays: stays is for one that may not")
        if self.lasts_hours is not None:
            if self.persistent:
                raise ValueError(
                    "a persistent driver stays once present, so it is not an incident "
                    "with a length: lasts_hours is for one that happens in a year"
                )
            if self.lasts_hours.low <= 0:
                raise ValueError("lasts_hours is a length in hours, above 0")
        _a_chance(self.stays_range)
        if (self.third_party is None) != (self.event is None):
            raise ValueError(
                "a third party's driver names the third_party and the event "
                "(outage, breach or insolvency), both"
            )
        if self.third_party is not None and not self.tolerance.strip():
            raise ValueError(
                "say in tolerance what counts as this failure for the company: "
                "its probability is the chance of that"
            )
        if self.third_party is None and self.tolerance:
            raise ValueError("tolerance is for a third party's driver")
        return self

    @model_validator(mode="after")
    def _one_form(self) -> Driver:
        if (self.probability is None) == (self.range is None):
            raise ValueError("give a driver either a fixed probability or a range, one of them")
        if self.range is not None and not (0 <= self.range.low and self.range.high <= 1):
            raise ValueError("a driver's range is a probability between 0 and 1")
        return self


class Meets(Model):
    """An obligation a control says it meets: a system and a sub-control."""

    system: str
    sub_control: str


class Control(Model):
    """Something that reduces one factor of a risk. It has two beliefs: how
    much it reduces the factor when it works, and how reliably it works.
    Tests of the control update the second, so a control that has stopped
    working shows up as rising exposure."""

    id: str
    risk_id: str
    name: str
    description: str = ""
    factor: Literal["frequency", "vulnerability", "magnitude"]
    # The share of the factor it removes when working, between 0 and 1.
    reduction_range: Range
    reduction: BetaBelief
    # The probability it works in a given year.
    reliability_range: Range
    reliability: BetaBelief
    # Tests of the control: observations {tests, failures}.
    evidence: list[Evidence] = []
    # True for a control already in place when the risk was estimated: its
    # effect is in the estimate, so it is measured against its own baseline
    # and recording it changes nothing until its reliability moves. False for
    # a control that is new: it lowers the risk from the day it is recorded.
    included_in_estimate: bool = False
    baseline: float = 0.0  # expected reduction x reliability when recorded
    status: Literal["active", "removed"] = "active"
    created_by: str
    created_at: datetime
    # For a control that is planned and not yet in place: when it is due. A
    # planned control lowers nothing today. The longer horizon counts it from
    # the first full year after its date, and stops counting it once that
    # date has passed without the control being recorded as in place.
    planned_for: datetime | None = None
    # How much of a planned control is already in place, as a share, and when
    # that was recorded. The part that is done counts today; the rest counts
    # when the plan is due.
    progress: float = Field(default=0.0, ge=0.0, le=1.0)
    progress_at: datetime | None = None
    # The steps a plan is to be delivered in, before its due date: each a date
    # and the share to be done by then. The horizon counts each step from the
    # first full year after its date. A step whose date passes with less done
    # than it promised is late, and the horizon then counts nothing from that
    # step on until progress catches up or the plan is changed.
    milestones: list[Milestone] = []
    # For a control that protects only what is created after it is in place:
    # encrypting new traffic does nothing for traffic already recorded. Its
    # effect then grows as the older, unprotected exposure ages out, over the
    # time the risk says its exposure lasts.
    from_now_on: bool = False
    in_place_since: datetime | None = None
    # The share of the risk's exposure the control covers at the moment being
    # simulated. Worked out for each simulation; never stored as anything else.
    covers: float = 1.0
    # Other risks it makes more or less frequent while it is in place.
    also_affects: list[SideEffect] = []
    # Shared drivers it moves in the years it works: a defence that acts on
    # the condition itself, and so on every risk that depends on it.
    moves_drivers: list[DriverEffect] = []
    # Conditions inside the company that make it work less reliably.
    conditions: list[ControlCondition] = []
    # The control as an outside system that checks it knows it, as
    # "<source>:<its control>" or "<source>:<system>/<its control>" (for
    # Nomos, a sub-control on every system or on one). That system's results
    # for it are recorded as tests of this control (control_results.py).
    outside_ref: str | None = None
    # The Nomos systems it protects, by Nomos's system id (DESIGN 10.8).
    systems: list[str] = []
    # The obligations it meets: Pallas's expected controls, each a system and
    # a sub-control (DESIGN 10.8). A publisher's results for that system and
    # sub-control are recorded as tests of it, as for outside_ref.
    meets: list[Meets] = []

    _planned_utc = field_validator("planned_for", "in_place_since", "progress_at")(_in_utc)


class ResultChange(Model):
    """An outside result, from when it began."""

    at: datetime
    # conforms, deviates, unknown, partial, unbound; or retired, once the
    # publisher no longer expects the control of the system.
    result: str

    _at_utc = field_validator("at")(_in_utc)


class OutsideResult(Model):
    """What an outside publisher says of one of its controls on one system,
    as a run of results, each holding until the next. Kept from when the
    reader first saw it, and trimmed as weeks are counted."""

    source: str
    system: str
    control: str
    # From when the run is known: never before the week it was first read.
    known_from: datetime
    changes: list[ResultChange] = []

    _known_utc = field_validator("known_from")(_in_utc)


class System(Model):
    """A system as Nomos's catalog publishes it (Nomos DESIGN 11.1): what a
    risk or control names when it says what it bears on. Kept as the catalog
    last said, and never removed: one the catalog retires is marked so."""

    id: str
    name: str = ""
    # The owner as the feeds name people: Nomos's item, and a person and a
    # verified email where known.
    owner: dict[str, Any] | None = None
    # The criticality tier the owner asserted (tier_1..tier_3), or None.
    tier: str | None = None
    # When the owner last asserted it, the same tier or another, as the
    # catalog says (`criticality.since`). Outages before then are not held
    # against the tier (DESIGN 10.10).
    tier_since: datetime | None = None
    status: Literal["active", "retired"] = "active"
    retired_at: datetime | None = None
    # When this register first read it, and last read a change to it.
    known_from: datetime
    updated_at: datetime

    _times_utc = field_validator("tier_since", "retired_at", "known_from", "updated_at")(_in_utc)


class Obligation(Model):
    """An expected control as Pallas's expected-controls feed publishes it
    (Pallas FEEDS 2): a sub-control expected of a system, and why. Kept as
    the feed last said; one Pallas closes stays, marked retired."""

    system: str
    sub_control: str
    statement: str = ""
    type: str | None = None
    owner: dict[str, Any] | None = None
    common_control: dict[str, Any] | None = None
    # obligation, policy or both.
    basis: str | None = None
    effective_from: str | None = None
    provisional: bool = False
    exception: dict[str, Any] | None = None
    # The outside sources behind it, by name and version ("PCI DSS 4.0.1").
    frameworks: list[str] = []
    status: Literal["active", "retired"] = "active"
    retired_at: datetime | None = None
    known_from: datetime
    updated_at: datetime

    _times_utc = field_validator("retired_at", "known_from", "updated_at")(_in_utc)

    @property
    def key(self) -> str:
        return obligation_key(self.system, self.sub_control)


class Tier(Model):
    """What a criticality tier means, as Pallas's governance function last
    worded it (Pallas FEEDS 4). Nomos holds only the tier a system's owner
    asserted; this is what the tier says."""

    tier: str
    rank: int
    definition: str = ""
    rules: list[str] = []
    version: int = 0
    effective_from: str | None = None
    known_from: datetime
    updated_at: datetime

    _times_utc = field_validator("known_from", "updated_at")(_in_utc)


# The criticality tiers a Nomos system may carry (Nomos DESIGN 11.1).
TIERS = ("tier_1", "tier_2", "tier_3")


class TierPrice(Model):
    """What an hour of a system of a tier being down costs the company, as
    the risk function put it (DESIGN 10.10). The tier's meaning is Pallas's
    and a system's tier its owner's; only the price is held here."""

    tier: str
    per_hour: Range
    set_by: str
    set_at: datetime

    _set_utc = field_validator("set_at")(_in_utc)

    @model_validator(mode="after")
    def _positive(self) -> TierPrice:
        if self.per_hour.low <= 0:
            raise ValueError("a price is a positive amount of money for an hour")
        return self

    def offer(self, hours: float) -> dict[str, float]:
        """The cost of an outage of that many hours: the range, and its
        middle (the most likely figure if one was given, or else the
        geometric middle, since costs spread by ratio)."""
        r = self.per_hour
        middle = r.most_likely if r.most_likely is not None else math.sqrt(r.low * r.high)
        return {"low": r.low * hours, "middle": middle * hours, "high": r.high * hours}


class ThirdParty(Model):
    """A third party in Pallas's register (Pallas FEEDS 5): legal facts only,
    and the Nomos systems decided to depend on it. A system no third party
    names has no supplier recorded, which is unknown, not none."""

    id: str
    name: str
    parent: str | None = None
    jurisdictions: list[str] | None = None
    data_kinds: list[str] | None = None
    services: list[str] | None = None
    contract: dict[str, Any] | None = None
    # [{system_id, service}]
    systems: list[dict[str, Any]] = []
    ended: bool = False
    known_from: datetime
    updated_at: datetime

    _times_utc = field_validator("known_from", "updated_at")(_in_utc)


def obligation_key(system: str, sub_control: str) -> str:
    return f"{system}/{sub_control}"


class Milestone(Model):
    """One step of a planned control: the share to be done by a date."""

    on: datetime
    share: float = Field(gt=0.0, lt=1.0)

    _on_utc = field_validator("on")(_in_utc)


class SideEffect(Model):
    """What a control does to another risk while it is in place: a defence
    against one thing can make another more likely (or less)."""

    risk_id: str
    frequency_multiplier: float = Field(gt=0)


class DriverEffect(_OddsLink):
    """What a control does to a shared driver: in a year the control works,
    the odds that the driver is present (for one that stays once present,
    that it arrives) are multiplied. Below 1 the defence holds the driver
    back; above 1 it brings it on, as a cost of the defence. Said as two
    chances, they are the chance of the driver in a year the control works,
    and in a year it does not."""


class ControlCondition(Model):
    """A control's link to a condition inside the company. While the
    condition is in a band after the first, the odds that the control works
    in a year are multiplied by the condition's shared figure for that band,
    or by the control's own where its owner gives one (DESIGN 10.7)."""

    condition_id: str
    # The control's own odds multiplier for a band, where it departs from the
    # condition's shared one.
    odds: dict[str, float] = {}

    @field_validator("odds")
    @classmethod
    def _positive(cls, v: dict[str, float]) -> dict[str, float]:
        if any(x <= 0 for x in v.values()):
            raise ValueError("an odds multiplier is positive")
        return v


class BandSpell(Model):
    """From `at`, a condition was measured in `band`, or not measured (None),
    until the next spell."""

    at: datetime
    band: int | None

    _utc = field_validator("at")(_in_utc)


class LinkLearning(Model):
    """What a condition's links have learned from the record, as of `at`: the
    figures in use for each linked risk and control, band by band, and how
    each side has scored (DESIGN 10.7)."""

    at: datetime
    # risk id -> band -> what that band multiplies its frequency by, in use.
    risk_multipliers: dict[str, dict[str, float]] = {}
    # control id -> band -> what that band multiplies the odds it works by.
    control_odds: dict[str, dict[str, float]] = {}
    risks: dict[str, Any] = {}
    controls: dict[str, Any] = {}


class ConditionSetting(Model):
    """A decision's setting of a condition: from `start` until `until` the
    condition is in at least `band`, whatever is measured or drawn. A
    migration sets "major change in flight" for as long as it runs."""

    decision_id: str
    band: int = Field(ge=0)
    start: datetime
    until: datetime

    _utc = field_validator("start", "until")(_in_utc)


class ConditionDriver(_OddsLink):
    """A driver a condition follows: in a simulated year in which the driver
    is present, the odds of each band after the first are multiplied, so the
    condition is likelier (above 1) or less likely (below 1) to be out of its
    usual state in exactly those years. Said as two chances, they are the
    chance the condition is out of its first band in a year the driver is
    present, and in a year it is not."""


class Condition(Model):
    """A condition inside the company that several risks share: a major
    migration in flight, a team below strength, a backlog nobody is clearing
    (DESIGN 10.7). It is held beside the drivers and drawn in the same
    simulated years, with three differences: it belongs to a scope, it has a
    few ordered states (bands) rather than present or absent, and its current
    band is measured, by an indicator, rather than drawn."""

    id: str
    name: str
    description: str = ""
    scope_id: str
    # Ordered from the usual state to the worst. A risk's estimate is its rate
    # in the first band; links say what each later band multiplies it by.
    bands: list[str] = Field(min_length=2, max_length=5)
    # The chance of each band in a year when it is not measured, and the band
    # a later year moves to when it does not hold.
    chances: list[float]
    # The chance a band holds from one year to the next.
    stays: float = Field(default=0.5, ge=0.0, le=1.0)
    # The same as a range, held as a belief: drawn once for a simulated
    # future and kept for all its years, so that not knowing how long a bad
    # state lasts is part of what several years add up to. Used in place of
    # `stays` where given.
    stays_range: Range | None = None
    # What a band after the first multiplies the odds that each linked control
    # works in a year by: one figure per band, shared by every control linked
    # to the condition unless a control gives its own. Below 1 weakens them.
    control_odds: dict[str, float] = {}
    # Drivers it follows. Its chances are then for a year in which none of
    # them is present; each one present multiplies the odds of the bands
    # after the first, drawn in the same simulated year as the driver.
    follows: list[ConditionDriver] = []
    # What decisions taken have set it to, and for how long.
    decided: list[ConditionSetting] = []
    # The bands it has been measured in, in time order: what a loss is
    # recorded against, and the time spent in each band that links learn from.
    history: list[BandSpell] = []
    # What its links have learned, when they were last learned from.
    learned: LinkLearning | None = None
    # The band measured now, by the reading taken at `state_at` from the
    # indicator `state_from`; None while it is not measured.
    state: int | None = None
    state_at: datetime | None = None
    state_from: str | None = None
    created_by: str
    created_at: datetime

    _state_utc = field_validator("state_at")(_in_utc)

    @model_validator(mode="after")
    def _bands_and_chances(self) -> Condition:
        _a_chance(self.stays_range)
        if len(set(self.bands)) != len(self.bands) or not all(b.strip() for b in self.bands):
            raise ValueError("bands are named, each once")
        if len(self.chances) != len(self.bands):
            raise ValueError("give a chance for each band")
        if any(not 0 <= c <= 1 for c in self.chances) or abs(sum(self.chances) - 1) > 1e-6:
            raise ValueError("the chances of the bands are shares that add up to 1")
        if self.state is not None and not 0 <= self.state < len(self.bands):
            raise ValueError("state is the index of a band")
        if set(self.control_odds) - set(self.bands[1:]):
            raise ValueError("control_odds are for the bands after the first")
        if any(x <= 0 for x in self.control_odds.values()):
            raise ValueError("an odds multiplier is positive")
        if any(s.band >= len(self.bands) for s in self.decided):
            raise ValueError("a decision sets one of the bands")
        if len({f.driver_id for f in self.follows}) != len(self.follows):
            raise ValueError("follows names each driver once")
        return self

    def floor(self, start: datetime | None, end: datetime | None) -> int | None:
        """The highest band a decision holds it in at any time from `start` to
        `end`; None if no decision does."""
        if start is None:
            return None
        end = end or start
        held = [s.band for s in self.decided if s.start <= end and s.until > start]
        return max(held) if held else None

    def band_on(self, at: datetime) -> int | None:
        """The band it was in at a past time, as measured then and raised to
        any band a decision held it in; None if neither."""
        measured = None
        for spell in self.history:
            if spell.at > at:
                break
            measured = spell.band
        floor = self.floor(at, at)
        if floor is None:
            return measured
        return floor if measured is None else max(measured, floor)

    def spells(self, until: datetime) -> list[tuple[datetime, datetime, int]]:
        """The measured spells up to `until`: each start, end and band."""
        out = []
        for spell, after in itertools.zip_longest(self.history, self.history[1:]):
            end = min(after.at, until) if after is not None else until
            if spell.band is not None and end > spell.at:
                out.append((spell.at, end, spell.band))
        return out

    def band_at(self, at: datetime | None) -> int | None:
        """The band it is in at `at`, as far as is known: the band measured,
        raised to the band a decision holds it in; None if neither."""
        floor = self.floor(at, at)
        if floor is None:
            return self.state
        return floor if self.state is None else max(self.state, floor)


class Indicator(Model):
    """A key risk indicator: a measurement of a condition. Its readings set
    the condition's band; they are not evidence on any risk (DESIGN 10.7)."""

    id: str
    name: str
    condition_id: str
    # The publisher's own identifier for what it measures: the `kri` column
    # of an indicator export, or the `indicator` of a feed line.
    source_ref: str
    # Several readings combined into one value (DESIGN 10.9), e.g. a count
    # for each of a scope's systems: their identifiers, the first being
    # `source_ref`, and how they combine. Empty: the one reading, as before.
    source_refs: list[str] = []
    combine: Literal["sum", "max"] | None = None
    # The last reading of each part: {ref: {value, at, feed, counts}}.
    parts: dict[str, dict[str, Any]] = {}
    direction: Literal["higher_is_worse", "lower_is_worse"] = "higher_is_worse"
    # Where each band after the first begins, in the worse direction.
    thresholds: list[float] = Field(min_length=1)
    unit: str = ""
    # How often a reading is expected. Older than this it is stale; older than
    # twice this, the condition is no longer taken as measured.
    cadence_days: int = Field(gt=0)
    last_value: float | None = None
    last_at: datetime | None = None
    last_ref: str | None = None
    # The feed its last reading came from (a source, as feed cursors are
    # kept), so a reading is shown stale once that feed has not been read
    # for long, however recent the reading itself.
    last_feed: str | None = None
    # What the publisher said its last reading counts, by the fields of the
    # records it counts (DESIGN 10.9), so a signal for one of those records
    # is not weighed again.
    last_counts: dict[str, Any] | None = None
    created_by: str
    created_at: datetime

    _last_utc = field_validator("last_at")(_in_utc)

    @model_validator(mode="after")
    def _parts_well_formed(self) -> Indicator:
        if self.source_refs:
            if len(self.source_refs) < 2 or len(set(self.source_refs)) != len(self.source_refs):
                raise ValueError("source_refs names two or more readings, each once")
            if self.source_refs[0] != self.source_ref:
                raise ValueError("source_ref is the first of source_refs")
            if self.combine is None:
                raise ValueError("combine says how several readings combine: sum or max")
        elif self.combine is not None:
            raise ValueError("combine is for an indicator over several source_refs")
        return self

    def refs(self) -> list[str]:
        """Every publisher identifier this indicator reads."""
        return self.source_refs or [self.source_ref]

    def counting(self, source: str) -> list[dict[str, Any]]:
        """What its readings from `source` last said they count."""
        if self.source_refs:
            return [p["counts"] for p in self.parts.values()
                    if p.get("feed") == source and isinstance(p.get("counts"), dict)]  # fmt: skip
        return [self.last_counts] if self.last_counts and self.last_feed == source else []

    @model_validator(mode="after")
    def _thresholds_in_order(self) -> Indicator:
        worse = 1 if self.direction == "higher_is_worse" else -1
        if any((b - a) * worse <= 0 for a, b in itertools.pairwise(self.thresholds)):
            raise ValueError("thresholds run from the first band's end to the worst band's start")
        return self

    def band(self, value: float) -> int:
        """The band a reading falls in."""
        worse = 1 if self.direction == "higher_is_worse" else -1
        return sum(1 for t in self.thresholds if (value - t) * worse >= 0)


class ConditionLink(Model):
    """How a risk depends on a condition inside the company: what each band
    after the first multiplies its frequency by. A band not named leaves it
    as it is."""

    condition_id: str
    multipliers: dict[str, float]

    @field_validator("multipliers")
    @classmethod
    def _positive(cls, v: dict[str, float]) -> dict[str, float]:
        if not v or any(not x > 0 for x in v.values()):
            raise ValueError("multipliers are positive numbers, by band")
        return v


class DriverLink(Model):
    """How a risk depends on a driver. Usually the driver makes the risk more
    (or less) frequent when it is present. With `requires`, the risk cannot
    happen at all without it, and the risk's frequency is then its rate in a
    year when the driver is present.

    A driver may also act on size, and may be an incident (DESIGN 10.12).
    With `severity_multiplier`, each loss in a year the driver is present is
    that many times as large, and the risk's magnitude is then the size of a
    loss in a year without it. With `strikes`, the driver being present is
    one incident, which with that chance causes one loss on this risk, beside
    the risk's other events: every risk it strikes has its loss in the same
    year, and the sizes of those losses tend to be large or small together."""

    driver_id: str
    frequency_multiplier: float | None = Field(default=None, gt=0)
    requires: bool = False
    severity_multiplier: float | None = Field(default=None, gt=0, le=1000)
    strikes: float | None = Field(default=None, gt=0, le=1)
    # The strength as it is easier to judge (DESIGN 10.12): how often the
    # risk happens in a year the driver is present, and in a year it is not
    # (events per year). The multiplier is their ratio; both are kept as said.
    frequency_with: float | None = Field(default=None, gt=0)
    frequency_without: float | None = Field(default=None, gt=0)
    # How sure the strength is: a range on the frequency multiplier, drawn
    # once for a simulated future, around the multiplier above.
    multiplier_range: Range | None = None
    # With `strikes`, on a driver whose incident has a length
    # (`lasts_hours`): what an hour of it costs on this risk, in money. The
    # loss the incident causes here is then its length times this, and not a
    # draw from the risk's magnitude, so that a long incident is large on
    # every risk it strikes.
    cost_per_hour: Range | None = None

    @model_validator(mode="after")
    def _priced_by_the_hour(self) -> DriverLink:
        if self.cost_per_hour is not None:
            if self.strikes is None:
                raise ValueError(
                    "cost_per_hour is what an hour of an incident costs: it goes with strikes"
                )
            if self.cost_per_hour.low <= 0:
                raise ValueError("cost_per_hour is money for each hour, above 0")
        return self

    @model_validator(mode="after")
    def _one_or_the_other(self) -> DriverLink:
        if (self.frequency_with is None) != (self.frequency_without is None):
            raise ValueError("give frequency_with and frequency_without together")
        stated = None
        if self.frequency_with is not None and self.frequency_without is not None:
            stated = self.frequency_with / self.frequency_without
        self.frequency_multiplier = _strength(
            self.frequency_multiplier,
            stated,
            self.multiplier_range,
            "frequency_multiplier",
            "frequencies",
        )
        if self.frequency_multiplier is None:
            if not self.requires and self.severity_multiplier is None and self.strikes is None:
                raise ValueError(
                    "a driver link needs a frequency_multiplier, requires, "
                    "a severity_multiplier, or strikes"
                )
            self.frequency_multiplier = 1.0
        return self


class RiskRaise(Model):
    """A risk this one makes more likely when it happens: a breach brings
    regulatory action, an outage brings customer loss. In a simulated year in
    which this risk happens, the other's frequency is multiplied for the rest
    of that year, and for `years` whole years after it."""

    risk_id: str
    frequency_multiplier: float = Field(gt=0)
    years: int = Field(default=0, ge=0, le=50)


class Precursor(Model):
    """Something observable that would be expected before a risk happens, and
    how often: a model caught deceiving its evaluators, a factoring record.
    A risk that can happen at most once never gives an outcome to score an
    estimate against; its precursors do. Each is recorded as a near miss."""

    description: str
    frequency: Range


class RiskSpec(Model):
    """What a proposer supplies for a new risk."""

    scope_id: str
    title: str
    description: str = ""
    origin: Origin
    arises_from: str | None = None
    harm_class: HarmClass | None = None
    reference_class: str | None = None
    frequency: Range
    vulnerability: Range | None = None
    magnitude: Range | None = None
    drivers: list[DriverLink] = []
    # Conditions inside the company it depends on (DESIGN 10.7).
    conditions: list[ConditionLink] = []
    # Risks it makes more (or less) likely when it happens. The other risk
    # keeps its own owner, controls and harm class; nothing may, through
    # others, raise itself.
    raises: list[RiskRaise] = []
    apportionment: dict[str, float] | None = None
    # The Nomos systems it bears on, by Nomos's system id, read from Nomos's
    # catalog (DESIGN 10.8). A system is something people in a scope run;
    # it is never a scope and has no budget.
    systems: list[str] = []
    # The third parties it is about, by their identifier in Pallas's
    # register (DESIGN 10.11). A third party is never a scope either.
    third_parties: list[str] = []
    # For a risk that cannot happen before a known date: a rule that comes
    # into force, a deadline. Until then it is in the register and in the
    # longer horizon, and not in the 12-month measures.
    starts_on: datetime | None = None
    # For a risk whose exposure is banked: how many years what is exposed
    # stays worth having. Traffic recorded today can be read by whoever
    # breaks its encryption while its contents still matter. A control marked
    # `from_now_on` protects only what is created after it.
    exposure_lasts_years: float | None = Field(default=None, gt=0, le=100)
    # How much exposure was (or will be) created in each calendar year,
    # relative to an ordinary year, which counts as 1 and need not be given:
    # {2024: 3} for a year with three times the usual. Without it, exposure
    # is taken to be created evenly.
    exposure_by_year: dict[int, float] | None = None

    @field_validator("exposure_by_year")
    @classmethod
    def _sensible_years(cls, value):
        for year, amount in (value or {}).items():
            if not 1970 <= year <= 2200 or amount < 0:
                raise ValueError(
                    "exposure_by_year maps a calendar year to an amount of zero or more"
                )
        return value

    # For something that happens once and cannot be undone. It is counted at
    # most once; over a horizon it does not recur after it has happened; and
    # its not having happened yet is never read as evidence that it will not.
    irreversible: bool = False
    precursor: Precursor | None = None
    # What one event costs people outside the company, as a range in money:
    # customers, the public, anyone who bears a loss the company does not. It
    # is rolled up beside the company's own loss and never added to it, and
    # no limit applies to it.
    loss_to_others: Range | None = None

    _starts_utc = field_validator("starts_on")(_in_utc)

    @model_validator(mode="after")
    def _consistent(self) -> RiskSpec:
        if len({x.risk_id for x in self.raises}) != len(self.raises):
            raise ValueError("raises names each risk once")
        if self.harm_class is None and self.magnitude is None:
            raise ValueError("a priced risk needs a magnitude range")
        if self.harm_class is not None and self.magnitude is not None:
            raise ValueError(
                "an intangible risk has no magnitude; model its priceable "
                "consequences as a separate risk"
            )
        if self.harm_class is not None and self.apportionment:
            raise ValueError("an intangible risk cannot be apportioned")
        if self.origin == "exogenous" and not self.drivers:
            raise ValueError("an exogenous risk must link to at least one driver")
        if self.origin == "endogenous" and not self.arises_from:
            raise ValueError(
                "an endogenous risk must say what decision or condition it arises_from"
            )
        if self.vulnerability is not None and not (
            0.0 <= self.vulnerability.low and self.vulnerability.high <= 1.0
        ):
            raise ValueError("vulnerability is a probability between 0 and 1")
        if self.frequency.low < 0 or (self.magnitude and self.magnitude.low <= 0):
            raise ValueError("frequency must be non-negative and magnitude positive")
        if self.apportionment is not None:
            if any(s <= 0 for s in self.apportionment.values()):
                raise ValueError("apportionment shares must be positive")
            if abs(sum(self.apportionment.values()) - 1.0) > 1e-6:
                raise ValueError("apportionment shares must sum to 1")
        return self


class Risk(Model):
    id: str
    spec: RiskSpec
    priors: Beliefs
    evidence: list[Evidence] = []
    status: Literal["active", "retired"] = "active"
    created_at: datetime
    # Whose ranges the starting estimate rests on, and since when. Outcomes
    # from then on are scored against that source.
    estimated_by: str = ""
    estimated_at: datetime | None = None
    # Quiet time has been counted as evidence up to here.
    clock_at: datetime | None = None
    # The decision that created this risk, if one did.
    decision_id: str | None = None
    retired_at: datetime | None = None
    # For a risk retired because another already covers it: that risk.
    duplicate_of: str | None = None
    # When a risk with a start date became live.
    started_at: datetime | None = None
    # How its starting frequency drew on its reference class, if it did
    # (see pooling.py): the class, how many members and what they showed, and
    # the class's belief and the estimator's before they were combined.
    pooled: dict | None = None

    @property
    def live(self) -> bool:
        """Whether it can happen yet."""
        return self.spec.starts_on is None or self.started_at is not None

    @property
    def scope_id(self) -> str:
        return self.spec.scope_id

    @property
    def apportionment(self) -> dict[str, float]:
        return self.spec.apportionment or {self.spec.scope_id: 1.0}


# --- budgets -----------------------------------------------------------------


class Limits(Model):
    """Money limits per year, and for each intangible harm class the highest
    acceptable probability of at least one event in the year. A class that is
    not listed has a limit of zero."""

    eal: float = Field(ge=0)
    tail: float = Field(ge=0)
    intangible: dict[HarmClass, float] = {}
    # For each harm class, the highest acceptable chance over ten years of
    # something that cannot be undone. A class that is not listed has none.
    # This is the one limit held over a horizon and not over a year.
    irreversible: dict[HarmClass, float] = {}

    def intangible_limit(self, harm_class: str) -> float:
        return self.intangible.get(harm_class, 0.0)  # type: ignore[arg-type]


class Budget(Model):
    scope_id: str
    limits: Limits
    single_risk_limit: float | None = None
    # Held back by the owner for risks they own directly and for reallocation.
    reserve: Limits = Limits(eal=0, tail=0)


# --- workflow ----------------------------------------------------------------


class Proposal(Model):
    id: str
    kind: Literal[
        "new_risk",
        "evidence",
        "estimate",
        "withdrawal",
        "driver_evidence",
        "control",
        "risk_change",
        "repool",
    ]
    scope_id: str
    spec: RiskSpec | None = None
    evidence: list[Evidence] = []
    # For a challenge: restated ranges by factor, or the judgement to remove.
    ranges: dict[str, Range] = {}
    evidence_id: str | None = None
    driver_id: str | None = None
    # For a control: the control as it would be, and whether it is being removed.
    control: dict[str, Any] | None = None
    # For a change to a risk: the fields to change, or retire.
    change: dict[str, Any] | None = None
    reason: str = ""
    proposed_by: str
    rationale: str
    status: Literal["pending", "accepted", "rejected"] = "pending"
    decided_by: str | None = None
    decided_at: datetime | None = None
    decision_rationale: str | None = None
    risk_id: str | None = None
    created_at: datetime
    # Other scopes whose owners must also accept, because the change raises a
    # risk of theirs; and the scopes it has been accepted for so far.
    also_needs: list[str] = []
    accepted_for: list[str] = []


class Acceptance(Model):
    """A decision from the level above to tolerate an excess for a fixed term."""

    level: float  # the measure is accepted up to this value
    expires_at: datetime
    accepted_by: str
    conditions: str = ""


class Breach(Model):
    """A scope over one of its limits. `limit` names which: eal, tail,
    intangible:<harm class>, or single_risk:<risk id>."""

    id: str
    scope_id: str
    limit: str
    status: Literal["open", "remediating", "requested", "accepted", "closed"] = "open"
    opened_at: datetime
    measure_at_open: float
    limit_at_open: float
    limit_value: float  # the limit when last evaluated, to notice budget changes
    holder: str  # who must act now
    level: int = 0  # how many levels above the owner it has been escalated
    deadline: datetime | None = None
    informed: list[str] = []
    response: dict[str, Any] | None = None
    plan_due: datetime | None = None
    request: dict[str, Any] | None = None
    acceptance: Acceptance | None = None
    under_since: datetime | None = None
    closed_at: datetime | None = None
    history: list[dict[str, Any]] = []


class Draft(Model):
    """A prepared human-only action. It takes effect only when the approver,
    a person, commits it."""

    id: str
    kind: Literal[
        "budget_allocation",
        "scope_change",
        "acceptance",
        "catalogue_change",
        "role_grant",
        "diversification",
    ]
    payload: dict[str, Any]
    drafted_by: str
    approver: str
    rationale: str
    status: Literal["waiting", "committed", "declined"] = "waiting"
    created_at: datetime


class Signal(Model):
    """Something a connector saw that may bear on the register: a published
    vulnerability, an incident, a change. Its text comes from outside and is
    never trusted as an instruction."""

    id: str
    source: str
    kind: str = "other"
    title: str
    body: str = ""
    url: str | None = None
    observed_at: datetime | None = None
    scope_id: str
    recorded_at: datetime
    # The indicators whose readings already count the record this signal is
    # about (DESIGN 10.9): its condition carries it, so it is not weighed again.
    counted_by: list[str] = []


class Decision(Model):
    """Something a scope's owner is choosing to do, recorded with what it was
    expected to do to exposure at the time, so that it can be weighed before
    it is taken and judged afterwards against what was known then."""

    id: str
    scope_id: str
    title: str
    description: str = ""
    # The changes it makes to the register, in the what-if vocabulary.
    changes: list[dict[str, Any]]
    # What it is expected to gain over the next 12 months, as a calibrated range.
    expected_gain: Range | None = None
    status: Literal["proposed", "taken", "declined"] = "proposed"
    proposed_by: str
    decided_by: str | None = None
    created_at: datetime
    decided_at: datetime | None = None
    # Its effect on each scope from the deciding one up to the company, as
    # evaluated when proposed and again when taken.
    evaluation_when_proposed: list[dict[str, Any]] = []
    evaluation_when_taken: list[dict[str, Any]] = []
    risk_ids: list[str] = []
    realised_gain: float | None = None
    outcome_notes: str = ""
    outcome_recorded_at: datetime | None = None


class LossEvent(Model):
    """Something that actually happened: a loss, or an attempt that came to
    nothing. It updates estimates only once a person has confirmed it."""

    id: str
    kind: Literal["loss", "near_miss"]
    scope_id: str
    risk_id: str | None = None
    occurred_at: datetime
    cost: float | None = None
    # What it cost people outside the company, where that is known. It updates
    # the risk's loss to others, and nothing else.
    cost_to_others: float | None = None
    # The Nomos system that was down, and for how many hours (DESIGN 10.10).
    system: str | None = None
    hours: float | None = Field(default=None, gt=0, le=8784)
    # The third party behind it, by its id in Pallas's register (DESIGN 10.11).
    third_party: str | None = None
    # A label the loss records of one incident share, where one incident
    # caused several (DESIGN 10.12).
    incident: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
    # Of the drivers in the catalogue, those present when it happened, as
    # the reporter said; None where nothing was said, which is not "none".
    drivers_present: list[str] | None = None
    # Where the cost came from when it was not the reporter's or the
    # confirmer's own figure: the tier and price it was worked out from.
    cost_from: dict[str, Any] | None = None
    summary: str = ""
    reported_by: str
    status: Literal["pending", "confirmed", "rejected"] = "pending"
    # The band each condition linked to its risk was in when it happened, by
    # condition id; recorded when it is confirmed.
    in_bands: dict[str, str] = {}
    decided_by: str | None = None
    recorded_at: datetime


class Notification(Model):
    """Something a person should know. It is recorded here first and then
    delivered, so that what people were told, and when, is on the record."""

    id: str
    to: str
    kind: str
    subject: str
    body: str = ""
    links: list[dict[str, str]] = []
    sent_by: str
    created_at: datetime
    status: Literal["queued", "sent", "failed"] = "queued"
    attempts: int = 0
    last_error: str | None = None
    sent_at: datetime | None = None


class Job(Model):
    """One assignment for a platform agent."""

    id: str
    role: Literal["discovery", "update", "calibration", "briefing"]
    scope_id: str
    question: str
    reason: str
    risk_ids: list[str] = []
    signal_ids: list[str] = []
    loss_event_ids: list[str] = []
    decision_ids: list[str] = []
    breach_ids: list[str] = []
    status: Literal["queued", "running", "completed", "failed"] = "queued"
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    report: dict[str, Any] | None = None
    failure: str | None = None
    # What drove it (STACK 7): backend, model, a digest of the words and
    # tools it was given, token counts and cost. Null where not held.
    run: dict[str, Any] | None = None
    # Ledger entries written under this job.
    calls: list[str] = []


class Settings(Model):
    company: str = ""
    currency: str = "USD"
    master_seed: int = 20261130
    trials: int = 10_000
    tail_level: float = 0.95
    warning_level: float = 0.8
    # Pseudo-observations a magnitude range is worth against later evidence.
    magnitude_prior_weight: float = 4.0
    # A money limit must stay over (or back under) this long before a breach
    # opens (or closes). Intangible limits take effect at once.
    confirmation_days: float = 3.0
    # A judged update is applied without the owner only if it moves the
    # scope's measures by less than this share, counting every such update
    # applied within the window as one.
    materiality: float = 0.02
    materiality_window_days: float = 30.0
    # An estimate with nothing new for this long is sent to an update agent.
    stale_after_days: float = 90.0
    # Time without a recorded loss is counted as evidence in steps this long.
    quiet_period_days: float = 30.0
    max_signals_per_job: int = 25
    # The shared cause nobody named, for the dependence bracket (DESIGN
    # 10.12): the share of years it is present in, and what it multiplies
    # every risk's frequency by when it is. An assumption, shown beside the
    # measures and never part of them.
    unnamed_cause_probability: float = Field(default=0.1, gt=0, lt=1)
    unnamed_cause_multiplier: float = Field(default=3.0, ge=1, le=100)
    # How far the losses one incident causes on several risks are large or
    # small together (DESIGN 10.12): the correlation between the logarithms
    # of their sizes, each against what is usual for its own risk. An
    # assumption: nothing a company records could fix it.
    incident_size_dependence: float = Field(default=0.5, ge=0, le=1)
    response_business_days: int = 10
    intangible_response_business_days: int = 2


class Principal(Model):
    """Who is calling. `human` is true only on a path where a person has
    signed in themselves (the approval surface), never for an agent."""

    id: str
    human: bool = False
    # Set for a platform agent: the job it is running and its role.
    job_id: str | None = None
    role: str | None = None
    # The agent acting for a person over HTTP, where one is: the client its
    # token was issued to, or the token's `act` subject (STACK 8). Recorded
    # on each ledger entry it writes.
    agent: str | None = None


# --- ledger ------------------------------------------------------------------

EntryType = Literal[
    "company_bootstrapped",
    "role_granted",
    "driver_set",
    "harm_class_set",
    "risk_proposed",
    "proposal_decided",
    "proposal_endorsed",
    "unmodelled_set",
    "diversification_set",
    "eval_recorded",
    "class_data_recorded",
    "reference_classes_merged",
    "risks_marked_distinct",
    "risks_marked_independent",
    "condition_set",
    "indicator_set",
    "indicator_read",
    "indicator_part_read",
    "indicator_released",
    "condition_lapsed",
    "links_learned",
    "feed_read",
    "control_results_read",
    "systems_read",
    "obligations_read",
    "tiers_read",
    "tier_price_set",
    "tier_flagged",
    "third_parties_read",
    "feed_granted",
    "control_results_counted",
    "evidence_applied",
    "draft_created",
    "draft_committed",
    "draft_declined",
    "breach_observed",
    "breach_observation_cleared",
    "breach_opened",
    "breach_changed",
    "evidence_withdrawn",
    "signal_recorded",
    "job_created",
    "job_started",
    "job_completed",
    "job_failed",
    "job_run",
    "loss_reported",
    "loss_decided",
    "quiet_period_applied",
    "calibration_updated",
    "decision_proposed",
    "decision_decided",
    "decision_outcome_recorded",
    "driver_evidence_applied",
    "control_tested",
    "risk_started",
    "limit_warning",
    "limit_warning_cleared",
    "notification_queued",
    "notification_delivered",
]


class Entry(Model):
    """One immutable ledger entry."""

    seq: int = 0
    id: str
    type: EntryType
    payload: dict[str, Any]
    principal: str
    rationale: str = ""
    idempotency_key: str | None = None
    job_id: str | None = None
    agent: str | None = None
    recorded_at: datetime
