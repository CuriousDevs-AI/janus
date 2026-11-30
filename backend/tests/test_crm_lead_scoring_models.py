"""Lead scoring an admin sets: rules math, fading, negative signals, per-CRM models, the live
preview, versions with audit, the learned model (honest about history), recompute in batches,
lists by grade, workflow conditions, permissions and tenant isolation."""

import os
import random
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from janus_api.crm import scoring_config, scoring_learn
from janus_api.crm.background import run_once
from janus_api.crm.scoring_rules import (
    CustomFieldRule,
    Decay,
    EngagementRule,
    FieldPoints,
    LeadFacts,
    Negatives,
    Rules,
    SourceRule,
    WordsRule,
    evaluate,
    grade_for,
    top_reasons,
)
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def _facts(**over: object) -> LeadFacts:
    base: dict[str, object] = {
        "lead_id": 1,
        "crm_id": None,
        "stage": "new",
        "source": "indiamart",
        "source_label": "",
        "has_phone": True,
        "has_email": True,
        "has_company": False,
        "requirement": "Need 500 kg bulk cotton yarn every month",
        "name": "Ravi Kumar",
        "email": "ravi@textiles.in",
        "place": "Maharashtra",
        "created_at": NOW - timedelta(days=3),
        "last_activity_at": NOW - timedelta(days=1),
    }
    base.update(over)
    return LeadFacts(**base)  # type: ignore[arg-type]


def _rules(**over: object) -> Rules:
    data: dict[str, object] = {
        "fields": FieldPoints(phone=10, email=10, company=5, requirement=10),
        "sources": [SourceRule(source="indiamart", points=15)],
        "keywords": [WordsRule(words=["bulk", "wholesale"], points=10)],
        "locations": [WordsRule(words=["Maharashtra", "Gujarat"], points=5)],
        "engagement": [
            EngagementRule(signal="call", points=5, max=15),
            EngagementRule(signal="whatsapp_reply", points=10, max=20),
        ],
        "decay": Decay(afterDays=10, fadeDays=20, appliesTo="engagement"),
        "negatives": Negatives(
            spamWords=["lottery"], jobSeekerWords=["resume", "job"],
            competitorDomains=["rival.co.in"],
        ),
    }
    data.update(over)
    return Rules(**data)  # type: ignore[arg-type]


# --- Rules arithmetic (no database) -------------------------------------------------------------


def test_rules_add_fields_source_words_place_and_capped_engagement() -> None:
    facts = _facts(signals={"call": 5, "whatsapp_reply": 1})
    result = evaluate(_rules(), facts, NOW, {"call": "Calls made"})
    got = {p.key: p.points for p in result.contributions}
    assert got == {
        "has_phone": 10,
        "has_email": 10,
        "has_requirement": 10,
        "source:indiamart": 15,
        "keyword:0": 10,
        "location:0": 5,
        "signal:call": 15,  # 5 calls x 5, capped at 15
        "signal:whatsapp_reply": 10,
    }
    assert result.score == 85
    assert grade_for(result.score, 70, 40) == "hot"
    labels = {p.key: p.label for p in result.contributions}
    assert labels["source:indiamart"] == "Came from IndiaMART"
    assert labels["keyword:0"] == 'Asked about "bulk"'
    assert labels["signal:call"] == "Calls made ×5"
    # Why this score: the three biggest, largest first.
    top = top_reasons(result.contributions)
    assert [r["key"] for r in top] == ["signal:call", "source:indiamart", "has_email"]


def test_words_match_whole_words_and_score_is_clamped() -> None:
    # "bulky" is not "bulk"; nothing matched leaves only the fields.
    facts = _facts(requirement="A bulky parcel for delivery please", place="Kerala")
    got = {p.key for p in evaluate(_rules(), facts, NOW).contributions}
    assert "keyword:0" not in got and "location:0" not in got
    many = _rules(fields=FieldPoints(phone=100, email=100, company=0, requirement=0))
    assert evaluate(many, facts, NOW).score == 100
    negative = _rules(
        fields=FieldPoints(phone=-100, email=-100, company=0, requirement=0), sources=[]
    )
    assert evaluate(negative, facts, NOW).score == 0


def test_engagement_points_fade_after_the_quiet_days() -> None:
    rules = _rules()
    busy = _facts(signals={"call": 2}, last_activity_at=NOW - timedelta(days=10))
    fresh = evaluate(rules, busy, NOW)
    assert "decay" not in {p.key for p in fresh.contributions}
    # 20 days quiet: 10 days past the 10 before fading, over 20 days, so half of 10 points go.
    quiet = evaluate(rules, _facts(signals={"call": 2}, last_activity_at=NOW - timedelta(days=20)),
                     NOW)
    decay = next(p for p in quiet.contributions if p.key == "decay")
    assert decay.points == -5 and decay.label == "Quiet for 20 days"
    assert quiet.score == fresh.score - 5
    # Long gone: all engagement points faded, the rest stays.
    gone = evaluate(rules, _facts(signals={"call": 2}, last_activity_at=NOW - timedelta(days=90)),
                    NOW)
    assert next(p.points for p in gone.contributions if p.key == "decay") == -10
    # Applied to everything: every positive point fades.
    everything = _rules(decay=Decay(afterDays=10, fadeDays=20, appliesTo="all"))
    gone_all = evaluate(
        everything, _facts(signals={"call": 2}, last_activity_at=NOW - timedelta(days=90)), NOW
    )
    assert gone_all.score == 0


def test_negative_signals_spam_job_seekers_competitors_and_lost_before() -> None:
    rules = _rules()
    base = evaluate(rules, _facts(), NOW).score
    spam = evaluate(rules, _facts(requirement="You won a LOTTERY, claim now"), NOW)
    assert any(p.key == "spam" and p.points == -30 for p in spam.contributions)
    job = evaluate(rules, _facts(requirement="Sending my resume for a job"), NOW)
    keys = {p.key: p.points for p in job.contributions}
    assert keys["job_seeker"] == -40
    rival = evaluate(rules, _facts(email="buyer@sales.rival.co.in"), NOW)
    assert {p.key: p.points for p in rival.contributions}["competitor"] == -50
    lost = evaluate(rules, _facts(lost_before=True), NOW)
    assert lost.score == base - 15
    assert top_reasons(rival.contributions)[0]["key"] == "competitor"


def test_custom_field_rules() -> None:
    rules = _rules(
        customFields=[
            CustomFieldRule(fieldId="7", op="is", value="Distributor", points=12),
            CustomFieldRule(fieldId="8", op="at_least", value="1,00,000", points=8),
            CustomFieldRule(fieldId="9", op="filled", value="", points=3),
            CustomFieldRule(fieldId="10", op="contains", value="pune", points=4),
        ]
    )
    facts = _facts(custom={"7": "distributor", "8": "250000", "9": "", "10": "Pune East"})
    got = {p.key: p.points for p in evaluate(rules, facts, NOW, None, {"7": "Buyer type"})
           .contributions}
    assert got["custom:7:is"] == 12 and got["custom:8:at_least"] == 8
    assert got["custom:10:contains"] == 4 and "custom:9:filled" not in got
    label = next(
        p.label for p in evaluate(rules, facts, NOW, None, {"7": "Buyer type"}).contributions
        if p.key == "custom:7:is"
    )
    assert label == "Buyer type is Distributor"


def test_rules_reject_bad_settings() -> None:
    with pytest.raises(ValueError):
        Rules(stages={"converted": 10})
    with pytest.raises(ValueError):
        scoring_config.ModelIn(hotAt=40, warmAt=60)
    clean = Negatives(competitorDomains=["@Rival.co.in", "www.other.com", "not a domain"])
    assert clean.competitorDomains == ["rival.co.in", "other.com"]


# --- The learned model on synthetic history (no database) ---------------------------------------


def _history(won: int, lost: int, seed: int = 7) -> list[scoring_learn.Example]:
    rng = random.Random(seed)
    out = []
    for i in range(won + lost):
        is_won = i < won
        # Won leads mostly gave an email and replied on WhatsApp; lost ones mostly looked for a
        # job or came from an import. Noise keeps it from being perfectly separable.
        has_email = rng.random() < (0.85 if is_won else 0.3)
        replies = rng.randint(1, 4) if rng.random() < (0.7 if is_won else 0.2) else 0
        source = "referral" if rng.random() < (0.5 if is_won else 0.15) else "csv_import"
        facts = _facts(
            lead_id=i + 1,
            has_email=has_email,
            email="a@b.in" if has_email else "",
            source=source,
            lost_before=rng.random() < (0.05 if is_won else 0.4),
            signals={"whatsapp_reply": replies} if replies else {},
            created_at=NOW - timedelta(days=i % 300),
        )
        out.append(scoring_learn.Example(facts, is_won))
    return out


SIGNALS = ["call", "whatsapp_reply"]
LABELS = {"call": "Calls made", "whatsapp_reply": "Replied on WhatsApp"}


def test_learned_model_says_when_there_is_not_enough_history() -> None:
    result = scoring_learn.learn(_history(12, 40), SIGNALS, LABELS, 70, 40)
    assert result.status == "not_enough" and result.model is None
    assert (result.won, result.lost) == (12, 40)


def test_learned_model_finds_the_right_factors_and_is_accurate_on_held_out_leads() -> None:
    result = scoring_learn.learn(_history(120, 140), SIGNALS, LABELS, 70, 40)
    assert result.status == "ready" and result.model is not None
    factors = {f["key"]: f for f in result.metrics["factors"]}
    assert factors["has_email"]["direction"] == "up"
    assert factors["signal:whatsapp_reply"]["direction"] == "up"
    assert factors["lost_before"]["direction"] == "down"
    assert factors["source:referral"]["direction"] == "up"
    assert factors["has_email"]["withRate"] > factors["has_email"]["withoutRate"]
    assert factors["has_email"]["label"] == "Has an email address"
    # Measured on one lead in four held back from fitting.
    assert result.metrics["heldOut"] > 40 and result.metrics["auc"] > 0.75
    bands = {b["grade"]: b for b in result.metrics["bands"]}
    assert set(bands) == {"hot", "warm", "cold"}
    # Explaining one lead: a strong lead scores high, its reasons point up.
    strong = _facts(source="referral", signals={"whatsapp_reply": 3})
    weak = _facts(source="csv_import", has_email=False, email="", lost_before=True)
    s_score, s_parts = result.model.explain(scoring_learn.features(strong, SIGNALS), LABELS)
    w_score, w_parts = result.model.explain(scoring_learn.features(weak, SIGNALS), LABELS)
    assert s_score > 70 > 30 > w_score
    assert all(p.points > 0 for p in top_reasons_parts(s_parts))
    assert all(p.points < 0 for p in top_reasons_parts(w_parts))
    # The stored model scores the same after a round trip.
    again = scoring_learn.Model.from_json(result.model.to_json())
    assert again is not None
    assert again.probability(scoring_learn.features(strong, SIGNALS)) == pytest.approx(
        result.model.probability(scoring_learn.features(strong, SIGNALS))
    )


def top_reasons_parts(parts: list) -> list:  # type: ignore[type-arg]
    return sorted(parts, key=lambda p: -abs(p.points))[:3]


def test_auc() -> None:
    assert scoring_learn.auc([0.9, 0.8, 0.2, 0.1], [1, 1, 0, 0]) == 1.0
    assert scoring_learn.auc([0.5, 0.5], [1, 0]) == 0.5
    assert scoring_learn.auc([0.5], [1]) is None


# --- Through the API and the worker -------------------------------------------------------------


@pytest.fixture
async def worker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _drain(worker: async_sessionmaker[AsyncSession]) -> None:
    for _ in range(100):
        if not await run_once(worker):
            return
    raise AssertionError("The worker never ran out of CRM jobs")


async def _learn(worker: async_sessionmaker[AsyncSession]) -> None:
    for _ in range(20):
        scoring_config._next_learn = 0.0
        if not await scoring_config.learn_once(worker):
            return
    raise AssertionError("Training never finished")


async def _lead(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    key: str,
    crm: str | None = None,
    **body: object,
) -> dict:  # type: ignore[type-arg]
    data = {"name": f"Buyer {key}", "phone": f"90033{abs(hash(key)) % 100000:05d}", **body}
    made = await client.post(
        "/v1/leads" + (f"?crm_id={crm}" if crm else ""),
        headers={**headers, "Idempotency-Key": key},
        json=data,
    )
    assert made.status_code in (200, 201), made.text
    return dict(made.json())


def _model(**over: object) -> dict:  # type: ignore[type-arg]
    body: dict[str, object] = {
        "mode": "rules",
        "hotAt": 60,
        "warmAt": 30,
        "rules": {
            "fields": {"phone": 10, "email": 10, "company": 0, "requirement": 0},
            "sources": [{"source": "manual", "points": 45}],
            "keywords": [],
            "locations": [],
            "customFields": [],
            "stages": {},
            "engagement": [{"signal": "note", "points": 5, "max": 10}],
            "decay": None,
            "negatives": {"spamWords": ["lottery"]},
        },
    }
    body.update(over)
    return body


async def test_settings_are_for_admins_and_each_save_is_a_version_with_audit(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    for method, path in (
        ("GET", "/v1/crm/lead-scoring"),
        ("PUT", "/v1/crm/lead-scoring/company"),
        ("POST", "/v1/crm/lead-scoring/company/preview"),
        ("POST", "/v1/crm/lead-scoring/company/retrain"),
        ("GET", "/v1/crm/lead-scoring/company/versions"),
    ):
        asked = await client.request(method, path, headers=rep, json=_model())
        assert asked.status_code == 403, (path, asked.text)

    first = (await client.get("/v1/crm/lead-scoring", headers=owner.headers)).json()
    company = first["models"][0]
    assert company["key"] == "company" and company["current"]["version"] == 0
    assert company["saved"] is None and company["learned"]["status"] == "waiting"
    assert {s["key"] for s in first["signals"]} >= {"call", "whatsapp_reply", "quote_viewed"}

    leads = [await _lead(client, owner.headers, f"v{i}") for i in range(3)]
    await _drain(worker)
    saved = await client.put("/v1/crm/lead-scoring/company", headers=owner.headers, json=_model())
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"version": 1, "queued": 3}
    again = await client.put(
        "/v1/crm/lead-scoring/company",
        headers=owner.headers,
        json=_model(hotAt=80, note="Stricter Hot"),
    )
    assert again.json()["version"] == 2
    history = (
        await client.get("/v1/crm/lead-scoring/company/versions", headers=owner.headers)
    ).json()
    assert [h["version"] for h in history] == [2, 1]
    assert history[0]["note"] == "Stricter Hot" and history[0]["savedBy"] == "Owner"
    async with admin_engine.begin() as db:
        audited = await db.scalar(
            text("SELECT count(*) FROM audit_log WHERE action = 'crm.lead_scoring.saved'")
        )
    assert audited == 2

    # The worker rescored every open lead in batches, with version 2.
    await _drain(worker)
    score = (await client.get(f"/v1/leads/{leads[0]['id']}/score", headers=owner.headers)).json()
    # Phone 10 + came in by hand 45 = 55: Warm under Hot at 80, Warm from 30.
    assert score["score"] == 55 and score["grade"] == "warm" and score["modelVersion"] == 2
    assert score["reasons"][0] == {
        "key": "source:manual",
        "label": "Came from a team member",
        "points": 45.0,
    }
    # A bad setting is refused, nothing saved.
    bad = await client.put(
        "/v1/crm/lead-scoring/company", headers=owner.headers, json=_model(hotAt=20, warmAt=30)
    )
    assert bad.status_code == 422


async def test_recompute_is_idempotent_and_runs_in_batches(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    for i in range(60):
        await _lead(client, owner.headers, f"b{i}")
    await _drain(worker)
    saved = await client.put("/v1/crm/lead-scoring/company", headers=owner.headers, json=_model())
    assert saved.json()["queued"] == 60
    async with admin_engine.begin() as db:
        waiting = await db.scalar(text("SELECT count(*) FROM crm_jobs WHERE kind = 'lead_score'"))
    assert waiting == 60
    # One worker pass takes a batch, not everything.
    assert await run_once(worker)
    async with admin_engine.begin() as db:
        left = await db.scalar(text("SELECT count(*) FROM crm_jobs WHERE kind = 'lead_score'"))
    assert 0 < left < 60
    await _drain(worker)

    async def snapshot() -> list[tuple]:  # type: ignore[type-arg]
        async with admin_engine.begin() as db:
            return [
                tuple(r)
                for r in (
                    await db.execute(
                        text(
                            "SELECT lead_id, score, grade, reasons::text, model_version"
                            " FROM crm_lead_scores ORDER BY lead_id"
                        )
                    )
                ).all()
            ]

    before = await snapshot()
    assert len(before) == 60 and all(row[4] == 1 for row in before)
    # Asking again, and running again, changes nothing.
    await client.post("/v1/leads/score-all", headers=owner.headers)
    await _drain(worker)
    assert await snapshot() == before


async def test_each_crm_can_have_its_own_model_and_go_back_to_the_company_one(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    made = await client.post("/v1/crm-workspaces", headers=owner.headers, json={"name": "Exports"})
    assert made.status_code == 201, made.text
    exports = made.json()["id"]
    home = await _lead(client, owner.headers, "home")
    abroad = await _lead(client, owner.headers, "abroad", crm=exports)
    await client.put("/v1/crm/lead-scoring/company", headers=owner.headers, json=_model())
    own = _model()
    own["rules"]["sources"] = [{"source": "manual", "points": 5}]  # type: ignore[index]
    saved = await client.put(f"/v1/crm/lead-scoring/{exports}", headers=owner.headers, json=own)
    assert saved.status_code == 200, saved.text
    assert saved.json()["queued"] == 1  # only the Exports lead
    await _drain(worker)

    async def score(lead: dict) -> int:  # type: ignore[type-arg]
        got = await client.get(f"/v1/leads/{lead['id']}/score", headers=owner.headers)
        return int(got.json()["score"])

    assert await score(home) == 55 and await score(abroad) == 15
    overview = (await client.get("/v1/crm/lead-scoring", headers=owner.headers)).json()
    by_key = {m["key"]: m for m in overview["models"]}
    assert by_key[str(exports)]["ownModel"] is True
    assert by_key[str(exports)]["current"]["rules"]["sources"][0]["points"] == 5

    # Back to the company model: its leads are rescored with it.
    back = await client.put(
        f"/v1/crm/lead-scoring/{exports}", headers=owner.headers, json=_model(inherits=True)
    )
    assert back.status_code == 200
    await _drain(worker)
    assert await score(abroad) == 55
    overview = (await client.get("/v1/crm/lead-scoring", headers=owner.headers)).json()
    assert {m["key"]: m for m in overview["models"]}[str(exports)]["ownModel"] is False
    # A CRM that does not exist here is not found.
    assert (
        await client.put("/v1/crm/lead-scoring/999999", headers=owner.headers, json=_model())
    ).status_code == 404


async def test_preview_scores_the_ten_most_recent_leads_without_saving(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    for i in range(12):
        await _lead(client, owner.headers, f"p{i}", requirement="Lottery winner, send fees")
    await _drain(worker)
    shown = await client.post(
        "/v1/crm/lead-scoring/company/preview", headers=owner.headers, json=_model()
    )
    assert shown.status_code == 200, shown.text
    body = shown.json()
    assert body["method"] == "rules" and len(body["leads"]) == 10
    assert body["leads"][0]["name"] == "Buyer p11"  # newest first
    first = body["leads"][0]
    # 10 + 45 - 30 for the spam word; the stored score is the default model's.
    assert first["score"] == 25 and first["grade"] == "cold"
    assert "currentScore" in first and "currentGrade" in first
    assert any(r["key"] == "spam" for r in first["reasons"])
    async with admin_engine.begin() as db:
        assert await db.scalar(text("SELECT count(*) FROM crm_scoring_versions")) == 0


async def _history_in_db(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    admin_engine: AsyncEngine,
    won: int,
    lost: int,
) -> None:
    """Leads won (with an email) and lost (mostly without), closed in the last months."""
    rng = random.Random(3)
    ids_won, ids_lost = [], []
    for i in range(won + lost):
        is_won = i < won
        email = (rng.random() < (0.9 if is_won else 0.2)) and f"buyer{i}@shop.in"
        lead = await _lead(
            client, headers, f"h{i}", **({"email": email} if email else {})
        )
        (ids_won if is_won else ids_lost).append(int(lead["id"]))
    async with admin_engine.begin() as db:
        if ids_won:
            await db.execute(
                text(
                    "INSERT INTO deals (tenant_id, crm_id, lead_id, name, amount, stage,"
                    " lost_reason, version, won_at, closed_at)"
                    " SELECT tenant_id, crm_id, id, 'Order', 1000, 'won', '', 1,"
                    " now() - interval '20 days', now() - interval '20 days'"
                    " FROM leads WHERE id = ANY(:ids)"
                ),
                {"ids": ids_won},
            )
            await db.execute(
                text("UPDATE leads SET stage = 'converted' WHERE id = ANY(:ids)"),
                {"ids": ids_won},
            )
        if ids_lost:
            await db.execute(
                text(
                    "UPDATE leads SET stage = 'lost', lost_category = 'other',"
                    " lost_at = now() - interval '30 days' WHERE id = ANY(:ids)"
                ),
                {"ids": ids_lost},
            )


async def test_learned_model_is_honest_about_too_little_history(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    await _history_in_db(client, owner.headers, admin_engine, won=5, lost=8)
    asked = await client.post("/v1/crm/lead-scoring/company/retrain", headers=owner.headers)
    assert asked.status_code == 202
    await _learn(worker)
    learned = (await client.get("/v1/crm/lead-scoring", headers=owner.headers)).json()[
        "models"
    ][0]["learned"]
    assert learned["status"] == "not_enough"
    assert (learned["won"], learned["lost"]) == (5, 8)
    assert (learned["minWon"], learned["minLost"]) == (30, 30)
    # Choosing Learned without a model scores with the rules, and says so.
    await client.put(
        "/v1/crm/lead-scoring/company", headers=owner.headers, json=_model(mode="learned")
    )
    lead = await _lead(client, owner.headers, "fresh")
    await _drain(worker)
    score = (await client.get(f"/v1/leads/{lead['id']}/score", headers=owner.headers)).json()
    assert score["method"] == "rules" and score["learnedScore"] is None


async def test_learned_model_trains_from_won_and_lost_and_scores_leads(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    await _history_in_db(client, owner.headers, admin_engine, won=34, lost=36)
    await client.put(
        "/v1/crm/lead-scoring/company",
        headers=owner.headers,
        json=_model(mode="blend", blendLearned=50),
    )
    await _learn(worker)
    learned = (await client.get("/v1/crm/lead-scoring", headers=owner.headers)).json()[
        "models"
    ][0]["learned"]
    assert learned["status"] == "ready", learned
    assert (learned["won"], learned["lost"]) == (34, 36)
    factors = {f["key"]: f for f in learned["metrics"]["factors"]}
    assert factors["has_email"]["direction"] == "up"
    assert learned["metrics"]["auc"] is not None and learned["trainedAt"]

    with_email = await _lead(client, owner.headers, "new-e", email="new@shop.in")
    without = await _lead(client, owner.headers, "new-n")
    await _drain(worker)
    a = (await client.get(f"/v1/leads/{with_email['id']}/score", headers=owner.headers)).json()
    b = (await client.get(f"/v1/leads/{without['id']}/score", headers=owner.headers)).json()
    assert a["method"] == "blend" and a["learnedScore"] is not None
    assert a["learnedScore"] > b["learnedScore"]
    assert any(r["key"] == "learned:has_email" and r["points"] > 0 for r in a["reasons"])
    # Not due again for a week: a second pass trains nothing.
    scoring_config._next_learn = 0.0
    assert not await scoring_config.learn_once(worker)


async def test_lists_sort_and_filter_by_grade_and_workflows_can_use_the_score(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    await client.put("/v1/crm/lead-scoring/company", headers=owner.headers, json=_model())
    hot = await _lead(client, owner.headers, "hot", email="hot@shop.in")
    cold = await _lead(client, owner.headers, "cold", requirement="lottery prize")
    warm = await _lead(client, owner.headers, "warm")
    # New leads are scored by the worker's sweep (missing scores) or when asked.
    async with worker() as db, db.begin():
        await db.execute(text("SELECT public.enqueue_crm_sweeps()"))
    await _drain(worker)
    listed = (await client.get("/v1/leads?sort=score", headers=owner.headers)).json()
    assert [row["id"] for row in listed] == [hot["id"], warm["id"], cold["id"]]
    assert [row["grade"] for row in listed] == ["hot", "warm", "cold"]
    assert listed[0]["score"] == 65
    only_hot = await client.get("/v1/leads?grade=hot", headers=owner.headers)
    assert [row["id"] for row in only_hot.json()] == [hot["id"]]
    assert only_hot.headers["X-Total-Count"] == "1"
    # Paging through by score never repeats or skips.
    page1 = (await client.get("/v1/leads?sort=score&limit=2", headers=owner.headers)).json()
    page2 = (
        await client.get(
            f"/v1/leads?sort=score&limit=2&after_id={page1[-1]['id']}", headers=owner.headers
        )
    ).json()
    assert [r["id"] for r in page1 + page2] == [hot["id"], warm["id"], cold["id"]]
    assert (await client.get("/v1/leads?grade=boiling", headers=owner.headers)).status_code == 422

    catalog = (await client.get("/v1/business/automation-catalog", headers=owner.headers)).json()
    lead_fields = {f["key"]: f["type"] for f in catalog["fields"]["lead"]}
    assert lead_fields["score"] == "number" and lead_fields["grade"] == "choice"
    assert [c["value"] for c in catalog["choices"]["lead.grade"]] == ["hot", "warm", "cold"]

    from janus_api.business import engine

    async with worker() as db, db.begin():
        from janus_api.core.tenancy import set_context

        await set_context(db, tenant_id=owner.tenant_id)
        record = await engine.load_record(db, owner.tenant_id, {"lead_id": int(hot["id"])})
    assert engine.evaluate(
        {"rules": [{"field": "lead.score", "op": "gte", "value": "60"}]}, record
    )[0]
    assert engine.evaluate(
        {"rules": [{"field": "lead.grade", "op": "eq", "value": "hot"}]}, record
    )[0]
    assert not engine.evaluate(
        {"rules": [{"field": "lead.grade", "op": "eq", "value": "cold"}]}, record
    )[0]


async def test_companies_never_see_each_others_scoring(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    first = await signup(client, mailbox)
    second = await signup(client, mailbox, "owner@second.example")
    made = await client.post("/v1/crm-workspaces", headers=first.headers, json={"name": "Retail"})
    retail = made.json()["id"]
    lead = await _lead(client, first.headers, "mine")
    await client.put("/v1/crm/lead-scoring/company", headers=first.headers, json=_model())
    await _drain(worker)

    theirs = (await client.get("/v1/crm/lead-scoring", headers=second.headers)).json()
    assert theirs["models"][0]["saved"] is None
    assert all(m["key"] != str(retail) for m in theirs["models"])
    assert (
        await client.get("/v1/crm/lead-scoring/company/versions", headers=second.headers)
    ).json() == []
    for method, path in (
        ("PUT", f"/v1/crm/lead-scoring/{retail}"),
        ("POST", f"/v1/crm/lead-scoring/{retail}/preview"),
        ("GET", f"/v1/crm/lead-scoring/{retail}/versions"),
    ):
        got = await client.request(method, path, headers=second.headers, json=_model())
        assert got.status_code == 404, (path, got.text)
    preview = (
        await client.post(
            "/v1/crm/lead-scoring/company/preview", headers=second.headers, json=_model()
        )
    ).json()
    assert preview["leads"] == []
    assert (
        await client.get(f"/v1/leads/{lead['id']}/score", headers=second.headers)
    ).status_code == 404
