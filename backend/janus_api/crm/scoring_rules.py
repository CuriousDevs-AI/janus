"""Scoring rules an admin sets, and the arithmetic that turns a lead's facts into 0-100.

Nothing here reads the database: `LeadFacts` is gathered by crm/scoring_facts.py and the rules
come from the saved version (crm/scoring_models.py). Every point given or taken is a
`Contribution` with a plain label, so the lead page can say why ("Came from IndiaMART +10").
"""

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

Grade = Literal["hot", "warm", "cold"]
GRADE_LABELS: dict[str, str] = {"hot": "Hot", "warm": "Warm", "cold": "Cold"}

# Lead stages the rules may give points for (a lead's own stage, before it becomes a deal).
STAGES = ("contacted", "qualified")

# --- The rules ----------------------------------------------------------------------------------

Points = int


class FieldPoints(BaseModel):
    phone: Points = Field(10, ge=-100, le=100)
    email: Points = Field(10, ge=-100, le=100)
    company: Points = Field(5, ge=-100, le=100)
    requirement: Points = Field(10, ge=-100, le=100)


class SourceRule(BaseModel):
    source: str = Field(min_length=1, max_length=40)
    points: Points = Field(ge=-100, le=100)


class WordsRule(BaseModel):
    """Points when any of these words appears (whole word, any case)."""

    words: list[str] = Field(min_length=1, max_length=30)
    points: Points = Field(ge=-100, le=100)

    @field_validator("words")
    @classmethod
    def _clean(cls, words: list[str]) -> list[str]:
        out = [w.strip() for w in words if w and w.strip()]
        if not out:
            raise ValueError("Add at least one word.")
        if any(len(w) > 60 for w in out):
            raise ValueError("Keep each word or phrase under 60 characters.")
        return out


CustomOp = Literal["filled", "is", "contains", "at_least", "at_most"]


class CustomFieldRule(BaseModel):
    fieldId: str = Field(pattern=r"^[0-9]{1,18}$")
    op: CustomOp = "is"
    value: str = Field("", max_length=200)
    points: Points = Field(ge=-100, le=100)


class EngagementRule(BaseModel):
    """`points` for each time it happened, up to `max` in all. A signal with no data scores 0."""

    signal: str = Field(min_length=1, max_length=40, pattern=r"^[a-z_]+$")
    points: Points = Field(ge=-50, le=100)
    max: Points = Field(ge=0, le=100)


class Decay(BaseModel):
    """After `afterDays` without anything happening, the points fade evenly to nothing over
    `fadeDays` more days. `appliesTo`: only engagement points, or every positive point."""

    afterDays: int = Field(14, ge=1, le=365)
    fadeDays: int = Field(30, ge=1, le=365)
    appliesTo: Literal["engagement", "all"] = "engagement"


class Negatives(BaseModel):
    spamWords: list[str] = Field(default_factory=list, max_length=50)
    spamPoints: Points = Field(-30, ge=-100, le=0)
    jobSeekerWords: list[str] = Field(default_factory=list, max_length=50)
    jobSeekerPoints: Points = Field(-40, ge=-100, le=0)
    competitorDomains: list[str] = Field(default_factory=list, max_length=50)
    competitorPoints: Points = Field(-50, ge=-100, le=0)
    lostBeforePoints: Points = Field(-15, ge=-100, le=0)

    @field_validator("spamWords", "jobSeekerWords")
    @classmethod
    def _words(cls, words: list[str]) -> list[str]:
        return [w.strip() for w in words if w and w.strip()][:50]

    @field_validator("competitorDomains")
    @classmethod
    def _domains(cls, domains: list[str]) -> list[str]:
        out = []
        for d in domains:
            d = d.strip().lower().removeprefix("@").removeprefix("www.")
            if d and re.fullmatch(r"[a-z0-9.-]{1,120}\.[a-z]{2,}", d):
                out.append(d)
        return out


class Rules(BaseModel):
    fields: FieldPoints = Field(default_factory=FieldPoints)
    sources: list[SourceRule] = Field(default_factory=list, max_length=30)
    keywords: list[WordsRule] = Field(default_factory=list, max_length=30)
    locations: list[WordsRule] = Field(default_factory=list, max_length=30)
    customFields: list[CustomFieldRule] = Field(default_factory=list, max_length=30)
    stages: dict[str, Points] = Field(default_factory=dict)
    engagement: list[EngagementRule] = Field(default_factory=list, max_length=30)
    decay: Decay | None = Field(default_factory=Decay)
    negatives: Negatives = Field(default_factory=Negatives)

    @field_validator("stages")
    @classmethod
    def _stages(cls, stages: dict[str, int]) -> dict[str, int]:
        out = {}
        for key, pts in stages.items():
            if key not in STAGES:
                raise ValueError(f"Stage points are for {', '.join(STAGES)} only.")
            out[key] = max(-100, min(100, int(pts)))
        return out


def default_rules() -> Rules:
    """What a company scores with before an admin changes anything: a sensible Indian B2B start."""
    return Rules(
        sources=[
            SourceRule(source="indiamart", points=10),
            SourceRule(source="website", points=10),
            SourceRule(source="meta_lead_ads", points=5),
            SourceRule(source="referral", points=15),
        ],
        keywords=[WordsRule(words=["bulk", "wholesale", "urgent", "monthly"], points=10)],
        stages={"contacted": 5, "qualified": 10},
        engagement=[
            EngagementRule(signal="call", points=4, max=16),
            EngagementRule(signal="whatsapp_reply", points=5, max=15),
            EngagementRule(signal="email_reply", points=5, max=10),
            EngagementRule(signal="meeting", points=8, max=16),
            EngagementRule(signal="note", points=2, max=6),
            EngagementRule(signal="quote_viewed", points=10, max=10),
            EngagementRule(signal="quote_accepted", points=20, max=20),
        ],
        decay=Decay(afterDays=14, fadeDays=30, appliesTo="engagement"),
        negatives=Negatives(
            spamWords=["loan", "lottery", "seo services", "crypto", "test"],
            jobSeekerWords=["job", "resume", "cv", "vacancy", "internship", "salary"],
        ),
    )


# --- A lead's facts -----------------------------------------------------------------------------


@dataclass
class LeadFacts:
    lead_id: int
    crm_id: int | None
    stage: str
    source: str
    source_label: str
    has_phone: bool
    has_email: bool
    has_company: bool
    requirement: str
    name: str
    email: str
    place: str  # the customer's state (place of supply), and its company's
    created_at: datetime
    last_activity_at: datetime
    # How many times each engagement signal happened ("call": 3, "whatsapp_reply": 1 …).
    signals: dict[str, int] = field(default_factory=dict)
    # Custom field values by definition id, as text ("" for empty).
    custom: dict[str, str] = field(default_factory=dict)
    lost_before: bool = False


@dataclass(frozen=True)
class Contribution:
    key: str
    label: str
    points: float
    engagement: bool = False


@dataclass
class RulesResult:
    score: int
    contributions: list[Contribution]


def _has_word(text: str, word: str) -> bool:
    w = word.strip().lower()
    if not w:
        return False
    return re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", text) is not None


def _first_word(text: str, words: list[str]) -> str | None:
    for word in words:
        if _has_word(text, word):
            return word
    return None


def _number(raw: str) -> float | None:
    try:
        return float(raw.replace(",", ""))
    except ValueError:
        return None


def _custom_match(rule: CustomFieldRule, value: str) -> bool:
    value = (value or "").strip()
    if rule.op == "filled":
        return bool(value)
    if not value:
        return False
    if rule.op == "is":
        return value.casefold() == rule.value.strip().casefold()
    if rule.op == "contains":
        return rule.value.strip().casefold() in value.casefold()
    have, want = _number(value), _number(rule.value)
    if have is None or want is None:
        return False
    return have >= want if rule.op == "at_least" else have <= want


def silence_days(facts: LeadFacts, now: datetime) -> int:
    last = facts.last_activity_at
    if last.tzinfo is None:
        last = last.replace(tzinfo=UTC)
    return max(0, (now - last).days)


def fade(decay: Decay | None, days: int) -> float:
    """How much of the faded points still count: 1 until `afterDays`, then down to 0."""
    if decay is None or days <= decay.afterDays:
        return 1.0
    return max(0.0, 1.0 - (days - decay.afterDays) / decay.fadeDays)


def evaluate(
    rules: Rules,
    facts: LeadFacts,
    now: datetime,
    signal_labels: dict[str, str] | None = None,
    custom_labels: dict[str, str] | None = None,
) -> RulesResult:
    labels = signal_labels or {}
    custom_names = custom_labels or {}
    parts: list[Contribution] = []

    def add(key: str, label: str, points: float, engagement: bool = False) -> None:
        if points:
            parts.append(Contribution(key, label, points, engagement))

    f = rules.fields
    if facts.has_phone:
        add("has_phone", "Has a phone number", f.phone)
    if facts.has_email:
        add("has_email", "Has an email address", f.email)
    if facts.has_company:
        add("has_company", "Company name given", f.company)
    if len(facts.requirement.strip()) >= 10:
        add("has_requirement", "Wrote what they need", f.requirement)

    for src in rules.sources:
        if src.source.lower() == facts.source.lower():
            add(f"source:{src.source}", f"Came from {source_word(src.source)}", src.points)
            break

    requirement = facts.requirement.lower()
    for i, kw in enumerate(rules.keywords):
        word = _first_word(requirement, kw.words)
        if word:
            add(f"keyword:{i}", f'Asked about "{word}"', kw.points)

    place = facts.place.lower()
    for i, loc in enumerate(rules.locations):
        word = _first_word(place, loc.words)
        if word:
            add(f"location:{i}", f"In {word}", loc.points)

    for cf in rules.customFields:
        if _custom_match(cf, facts.custom.get(cf.fieldId, "")):
            name = custom_names.get(cf.fieldId, "A custom field")
            what = {
                "filled": "is filled in",
                "is": f"is {cf.value}",
                "contains": f"has {cf.value}",
                "at_least": f"is at least {cf.value}",
                "at_most": f"is at most {cf.value}",
            }[cf.op]
            add(f"custom:{cf.fieldId}:{cf.op}", f"{name} {what}", cf.points)

    stage_pts = rules.stages.get(facts.stage, 0)
    if stage_pts:
        add("stage", f"Stage is {facts.stage}", stage_pts)

    for eng in rules.engagement:
        count = facts.signals.get(eng.signal, 0)
        if count <= 0:
            continue
        raw = count * eng.points
        pts = min(raw, eng.max) if eng.points >= 0 else max(raw, -eng.max)
        what = labels.get(eng.signal, eng.signal.replace("_", " "))
        add(f"signal:{eng.signal}", f"{what} ×{count}", pts, engagement=True)

    # Fading: the silence counts from the last thing that happened on the lead.
    days = silence_days(facts, now)
    keep = fade(rules.decay, days)
    if keep < 1.0 and rules.decay is not None:
        faded = [
            p
            for p in parts
            if p.points > 0 and (rules.decay.appliesTo == "all" or p.engagement)
        ]
        lost = sum(p.points for p in faded) * (1.0 - keep)
        if lost:
            add("decay", f"Quiet for {days} days", -round(lost, 1))

    n = rules.negatives
    text = f"{facts.requirement} {facts.name}".lower()
    spam = _first_word(text, n.spamWords)
    if spam:
        add("spam", f'Looks like spam ("{spam}")', n.spamPoints)
    job = _first_word(text, n.jobSeekerWords)
    if job:
        add("job_seeker", f'Looks like a job seeker ("{job}")', n.jobSeekerPoints)
    domain = facts.email.rsplit("@", 1)[-1].lower() if "@" in facts.email else ""
    if domain and any(domain == d or domain.endswith("." + d) for d in n.competitorDomains):
        add("competitor", f"Email from a competitor ({domain})", n.competitorPoints)
    if facts.lost_before:
        add("lost_before", "Lost this customer before", n.lostBeforePoints)

    total = sum(p.points for p in parts)
    return RulesResult(score=clamp(total), contributions=parts)


def clamp(value: float) -> int:
    return int(max(0, min(100, round(value))))


def grade_for(score: int, hot_at: int, warm_at: int) -> Grade:
    if score >= hot_at:
        return "hot"
    if score >= warm_at:
        return "warm"
    return "cold"


def top_reasons(parts: list[Contribution], n: int = 3) -> list[dict[str, object]]:
    """The few biggest pushes up or down, largest first: "why this score"."""
    ranked = sorted(parts, key=lambda p: (-abs(p.points), p.key))
    return [
        {"key": p.key, "label": p.label, "points": round(p.points, 1)} for p in ranked[:n]
    ]


SOURCE_WORDS = {
    "website": "your website",
    "whatsapp": "WhatsApp",
    "email": "email",
    "phone_call": "a phone call",
    "webhook": "a connected app",
    "api": "a connected app",
    "csv_import": "an import",
    "meta_lead_ads": "Meta ads",
    "messenger": "Messenger",
    "instagram_dm": "Instagram",
    "indiamart": "IndiaMART",
    "manual": "a team member",
    "referral": "a referral",
}


def source_word(source: str) -> str:
    return SOURCE_WORDS.get(source.lower(), source.replace("_", " "))
