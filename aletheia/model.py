"""Domain types. Everything stored in the ledger or the register is one of these."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

HarmClass = Literal["life_and_safety", "licence_to_operate", "integrity"]
HARM_CLASSES: tuple[str, ...] = ("life_and_safety", "licence_to_operate", "integrity")
Origin = Literal["endogenous", "exogenous"]
Factor = Literal["frequency", "vulnerability", "magnitude"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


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
    """One piece of observed evidence bearing on one factor of one risk."""

    id: str
    factor: Factor
    observations: dict[str, Any]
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


class Driver(Model):
    """A shared uncertain condition. In any simulated year it is either
    present or not; risks linked to it become more (or less) frequent when it
    is present."""

    id: str
    name: str
    description: str = ""
    probability: float = Field(ge=0.0, le=1.0)


class DriverLink(Model):
    driver_id: str
    frequency_multiplier: float = Field(gt=0)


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
    apportionment: dict[str, float] | None = None

    @model_validator(mode="after")
    def _consistent(self) -> RiskSpec:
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
    kind: Literal["new_risk"]
    scope_id: str
    spec: RiskSpec
    proposed_by: str
    rationale: str
    status: Literal["pending", "accepted", "rejected"] = "pending"
    decided_by: str | None = None
    decision_rationale: str | None = None
    risk_id: str | None = None
    created_at: datetime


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
    kind: Literal["budget_allocation", "scope_change", "acceptance"]
    payload: dict[str, Any]
    drafted_by: str
    approver: str
    rationale: str
    status: Literal["waiting", "committed", "declined"] = "waiting"
    created_at: datetime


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
    response_business_days: int = 10
    intangible_response_business_days: int = 2


class Principal(Model):
    """Who is calling. `human` is true only on a path where a person has
    signed in themselves (the approval surface), never for an agent."""

    id: str
    human: bool = False


# --- ledger ------------------------------------------------------------------

EntryType = Literal[
    "company_bootstrapped",
    "role_granted",
    "driver_set",
    "risk_proposed",
    "proposal_decided",
    "evidence_applied",
    "draft_created",
    "draft_committed",
    "draft_declined",
    "breach_observed",
    "breach_observation_cleared",
    "breach_opened",
    "breach_changed",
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
    recorded_at: datetime
