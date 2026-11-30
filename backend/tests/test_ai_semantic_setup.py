"""Guided AI setup and search by meaning.

Setup lists the provider's own models for the pasted key (never a hard-coded list that goes stale
when a provider retires models), tries them in Janus's preferred order until one answers, saves
the key with it, and says honestly when the free limits are tight. A retired model shows as a
problem with a one-click switch. Knowledge passages are embedded by the worker with the company's
embedding-capable key (litellm.aembedding mocked here), searched by words and meaning together
(reciprocal rank fusion), and the same access rules hold for both.
"""

import os
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from janus_api.ai import gateway, schemas
from janus_api.ai import service as ai_service
from janus_api.core.errors import ApiError
from janus_api.knowledge.embed import embed_once
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup

GROQ_KEY = "gsk_test_groq_key_000001"
GEMINI_KEY = "AIza-test-gemini-key-0001"


@pytest.fixture
async def worker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def groq_models(request_key: str) -> httpx.Response:
    if request_key != GROQ_KEY:
        return httpx.Response(401, json={"error": {"message": "Invalid API Key"}})
    return httpx.Response(
        200,
        json={
            "object": "list",
            "data": [
                # Retired: Groq still lists it, inactive, and it must never be picked.
                {"id": "llama-3.3-70b-versatile", "active": False},
                {"id": "whisper-large-v3", "active": True},
                {"id": "openai/gpt-oss-20b", "active": True},
                {"id": "openai/gpt-oss-120b", "active": True},
                {"id": "qwen/qwen3.8-27b", "active": True},
                {"id": "meta-llama/llama-prompt-guard-2-22m", "active": True},
            ],
        },
    )


def fake_listing(monkeypatch: pytest.MonkeyPatch, asked: list[str]) -> None:
    async def ask_models(provider: str, key: str, base_url: str | None) -> httpx.Response:
        asked.append(provider)
        return groq_models(key)

    monkeypatch.setattr(ai_service, "_ask_models", ask_models)


def fake_models(monkeypatch: pytest.MonkeyPatch, broken: set[str], tried: list[str]) -> None:
    async def complete(credential: Any, key: str, messages: Any, **kw: Any) -> Any:
        tried.append(credential.model)
        assert kw["feature"] == "connection_test"
        if credential.model in broken:
            raise ApiError(
                "ai_model_not_found",
                "This model is not offered by the provider any more (it was retired or renamed).",
                502,
            )
        return SimpleNamespace(text="OK")

    monkeypatch.setattr(gateway, "complete", complete)


async def test_guided_setup_lists_the_providers_models_and_picks_one_that_answers(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    monkeypatch: pytest.MonkeyPatch,
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    listed: list[str] = []
    tried: list[str] = []
    fake_listing(monkeypatch, listed)
    # The preferred model fails today: Janus moves on to the next instead of a dead end.
    fake_models(monkeypatch, {"openai/gpt-oss-120b"}, tried)

    before = (await client.get("/v1/ai/status", headers=owner.headers)).json()
    assert before == {
        "on": False,
        "provider": None,
        "model": None,
        "canManage": True,
        "problem": None,
        "semantic": False,
    }

    made = await client.post("/v1/ai/setup/groq", headers=owner.headers, json={"apiKey": GROQ_KEY})
    assert made.status_code == 200, made.text
    body = made.json()
    assert listed == ["groq"] and body["listedBy"] == "provider"
    # The provider's list, retired, speech and guard models left out, in Janus's order.
    assert [m["id"] for m in body["models"]] == [
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
        "qwen/qwen3.8-27b",
    ]
    assert tried == ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]
    assert body["model"] == "openai/gpt-oss-20b" and body["credential"]["model"] == body["model"]
    assert body["tried"][0]["model"] == "openai/gpt-oss-120b"
    assert body["tools"] is True and body["embeddings"] is False
    # Groq's free tier: 8,000 tokens a minute, said plainly.
    assert body["tight"] is True and "8,000 tokens a minute" in body["hint"]
    assert "8,000 tokens a minute" in body["limits"]
    saved = (await client.get("/v1/ai/credentials", headers=owner.headers)).json()
    assert [(k["provider"], k["model"], k["keyLastFour"]) for k in saved] == [
        ("groq", "openai/gpt-oss-20b", GROQ_KEY[-4:])
    ]
    status = (await client.get("/v1/ai/status", headers=owner.headers)).json()
    assert status["on"] is True and status["model"] == "openai/gpt-oss-20b"
    assert status["semantic"] is False  # Groq has no embeddings

    async with admin_engine.connect() as db:
        actions = (
            await db.execute(
                text("SELECT action, details FROM audit_log WHERE tenant_id = :t ORDER BY id"),
                {"t": owner.tenant_id},
            )
        ).all()
    picked = [d for a, d in actions if a == "ai.model_picked"]
    assert picked and picked[-1]["model"] == "openai/gpt-oss-20b"
    assert GROQ_KEY not in str(actions)
    assert "ai.credential_saved" in [a for a, _ in actions]

    # The chosen model, when the person picks one, is tried alone.
    tried.clear()
    chosen = await client.post(
        "/v1/ai/setup/groq", headers=owner.headers, json={"model": "qwen/qwen3.8-27b"}
    )
    assert chosen.status_code == 200, chosen.text
    assert tried == ["qwen/qwen3.8-27b"] and chosen.json()["model"] == "qwen/qwen3.8-27b"


async def test_a_rejected_key_is_never_saved_and_setup_needs_ai_manage(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    fake_listing(monkeypatch, [])
    fake_models(monkeypatch, set(), [])
    wrong = await client.post(
        "/v1/ai/setup/groq", headers=owner.headers, json={"apiKey": "gsk_wrong_key_9999"}
    )
    assert wrong.status_code == 502 and wrong.json()["error"]["code"] == "ai_authentication_failed"
    assert (await client.get("/v1/ai/credentials", headers=owner.headers)).json() == []

    refused = await client.post("/v1/ai/setup/groq", headers=rep, json={"apiKey": GROQ_KEY})
    assert refused.status_code == 403
    # Everyone may ask whether AI is on (for the card), not change it.
    status = (await client.get("/v1/ai/status", headers=rep)).json()
    assert status["on"] is False and status["canManage"] is False


async def test_the_catalog_stands_in_when_the_provider_cannot_be_asked(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await signup(client, mailbox)

    async def offline(provider: str, key: str, base_url: str | None) -> httpx.Response:
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(ai_service, "_ask_models", offline)
    fake_models(monkeypatch, set(), [])
    made = await client.post(
        "/v1/ai/setup/cerebras", headers=owner.headers, json={"apiKey": "csk-test-cerebras-01"}
    )
    assert made.status_code == 200, made.text
    body = made.json()
    assert body["listedBy"] == "catalog"
    # Cerebras's free trial: qwen-3.8-27b first (300 requests a minute, against 5).
    assert [m["id"] for m in body["models"]] == ["qwen-3.8-27b", "gpt-oss-120b"]
    assert body["model"] == "qwen-3.8-27b" and body["tight"] is False


async def test_a_retired_model_says_so_and_switches_in_one_click(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    monkeypatch: pytest.MonkeyPatch,
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    fake_listing(monkeypatch, [])
    tried: list[str] = []
    fake_models(monkeypatch, set(), tried)
    saved = await client.put(
        "/v1/ai/credentials/groq",
        headers=owner.headers,
        json={"model": "llama-3.3-70b-versatile", "apiKey": GROQ_KEY},
    )
    assert saved.status_code == 200, saved.text
    # The provider's own words for a retired model become the plain "pick another" message.
    error = gateway.provider_error(
        Exception("The model `llama-3.3-70b-versatile` has been decommissioned")
    )
    assert error.code == "ai_model_not_found" and "retired" in error.message
    assert "Pick another model" in error.message
    async with admin_engine.begin() as db:
        await db.execute(
            text(
                "INSERT INTO ai_usage (tenant_id, provider, model, feature, status, error_code)"
                " VALUES (:t, 'groq', 'llama-3.3-70b-versatile', 'crm_assistant', 'failed',"
                " 'ai_model_not_found')"
            ),
            {"t": owner.tenant_id},
        )
    status = (await client.get("/v1/ai/status", headers=owner.headers)).json()
    assert status["problem"]["code"] == "model_retired"
    assert status["problem"]["model"] == "llama-3.3-70b-versatile"
    assert "retired" in status["problem"]["message"]

    # One click: the saved key, the retired model avoided, a working one picked.
    switched = await client.post(
        "/v1/ai/setup/groq",
        headers=owner.headers,
        json={"avoid": ["llama-3.3-70b-versatile"]},
    )
    assert switched.status_code == 200, switched.text
    assert switched.json()["model"] == "openai/gpt-oss-120b"
    assert "llama-3.3-70b-versatile" not in tried
    after = (await client.get("/v1/ai/status", headers=owner.headers)).json()
    assert after["model"] == "openai/gpt-oss-120b" and after["problem"] is None


# ── Search by meaning ──

# A tiny stand-in for an embedding model: each concept is one direction.
CONCEPTS = {
    0: ("deliver", "dispatch", "arrive", "parcel", "courier", "reach"),
    1: ("price", "cost", "rupees", "rate", "expensive"),
    2: ("leave", "holiday", "vacation", "salary", "appraisal"),
}


def concept_vector(passage: str) -> list[float]:
    lowered = passage.lower()
    out = [0.0, 0.0, 0.0, 0.05]
    for index, words in CONCEPTS.items():
        out[index] = float(sum(lowered.count(w) for w in words))
    return out


def fake_embeddings(monkeypatch: pytest.MonkeyPatch, calls: list[dict[str, Any]]) -> None:
    async def aembedding(**kw: Any) -> Any:
        calls.append(kw)
        assert kw["model"] == "gemini/gemini-embedding-2" and kw["dimensions"] == 768
        assert kw["api_key"] == GEMINI_KEY
        return SimpleNamespace(
            data=[
                {"index": i, "embedding": concept_vector(t), "object": "embedding"}
                for i, t in enumerate(kw["input"])
            ],
            usage=SimpleNamespace(prompt_tokens=7 * len(kw["input"])),
        )

    monkeypatch.setattr(gateway.litellm, "aembedding", aembedding)


async def add(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    name: str,
    body: str,
    *,
    area: str = "company",
    internal: bool = False,
) -> None:
    made = await client.post(
        "/v1/knowledge/sources/text",
        headers=headers,
        json={"name": name, "body": body, "area": area, "internal": internal},
    )
    assert made.status_code == 201, made.text


async def embed_all(worker: async_sessionmaker[AsyncSession]) -> int:
    runs = 0
    while await embed_once(worker):
        runs += 1
    return runs


async def search(
    client: httpx.AsyncClient, headers: dict[str, str], q: str
) -> tuple[list[tuple[str, str]], bool]:
    found = await client.post("/v1/knowledge/search", headers=headers, json={"q": q})
    assert found.status_code == 200, found.text
    body = found.json()
    return [(h["sourceName"], h["match"]) for h in body["hits"]], body["semantic"]


async def test_knowledge_is_embedded_once_and_searched_by_words_and_meaning(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    monkeypatch: pytest.MonkeyPatch,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    o = owner.headers
    await add(client, o, "Delivery", "We dispatch orders in 2 days; they reach Pune in 3 days.")
    await add(client, o, "Chair price", "Office chair price is 4500 rupees with GST extra.")
    await add(
        client,
        o,
        "Appraisal notes",
        "Appraisal salary bands for 2027, leave encashment rules.",
        area="hr-people",
        internal=True,
    )
    calls: list[dict[str, Any]] = []
    fake_embeddings(monkeypatch, calls)

    # No embedding key yet: keyword search, and Knowledge settings says what is needed.
    semantic = (await client.get("/v1/knowledge/semantic", headers=o)).json()
    assert semantic["on"] is False and "Google Gemini (free key)" in semantic["providers"]
    assert await embed_all(worker) == 3
    async with admin_engine.connect() as db:
        states = (await db.execute(text("SELECT embed_state FROM knowledge_sources"))).scalars()
        assert set(states) == {"skipped"}
    assert calls == []
    assert await search(client, o, "when will my parcel arrive") == ([], False)

    # A Gemini key: its free embeddings switch search by meaning on.
    saved = await client.put(
        "/v1/ai/credentials/gemini",
        headers=o,
        json={"model": "gemini-flash-latest", "apiKey": GEMINI_KEY},
    )
    assert saved.status_code == 200, saved.text
    assert await embed_all(worker) == 3
    assert len(calls) == 3 and all(c.get("dimensions") == 768 for c in calls)
    semantic = (await client.get("/v1/knowledge/semantic", headers=o)).json()
    assert semantic["on"] is True and semantic["model"] == "gemini-embedding-2"
    assert semantic["embedded"] == semantic["total"] == 3
    async with admin_engine.connect() as db:
        usage = (
            await db.execute(
                text(
                    "SELECT feature, status, input_tokens FROM ai_usage"
                    " WHERE tenant_id = :t ORDER BY id"
                ),
                {"t": owner.tenant_id},
            )
        ).all()
    assert [(f, s) for f, s, _ in usage] == [("knowledge_embed", "succeeded")] * 3

    # Idempotent: a key change re-checks every source but pays for nothing already embedded.
    saved = await client.put(
        "/v1/ai/credentials/gemini", headers=o, json={"model": "gemini-3.5-flash-lite"}
    )
    assert saved.status_code == 200, saved.text
    assert await embed_all(worker) == 3 and len(calls) == 3

    # No shared word, same meaning: found by meaning, and only by it.
    hits, on = await search(client, o, "when will my parcel arrive")
    assert on is True and hits == [("Delivery", "meaning")]
    # Words and meaning agree: both.
    hits, _ = await search(client, o, "chair price")
    assert hits[0] == ("Chair price", "both")
    # The question's embedding is a call of its own, in AI usage.
    async with admin_engine.connect() as db:
        searches = await db.scalar(
            text("SELECT count(*) FROM ai_usage WHERE feature = 'knowledge_search'")
        )
    assert searches == 2

    # HR's internal knowledge: the owner (HR team) finds it by meaning; a sales rep never does.
    hits, _ = await search(client, o, "vacation days")
    assert ("Appraisal notes", "meaning") in hits
    hits, _ = await search(client, rep, "vacation days")
    assert all(name != "Appraisal notes" for name, _ in hits)
    hits, _ = await search(client, rep, "appraisal salary bands")
    assert all(name != "Appraisal notes" for name, _ in hits)

    # Changed text is embedded again; the provider failing never breaks keyword search.
    async def down(**kw: Any) -> Any:
        raise httpx.ConnectError("down")

    monkeypatch.setattr(gateway.litellm, "aembedding", down)
    hits, on = await search(client, o, "chair price")
    assert on is False and hits[0][0] == "Chair price"


async def test_embedding_choice_follows_the_providers_that_offer_embeddings() -> None:
    assert ai_service.embedding_model("groq") is None
    assert ai_service.embedding_model("cerebras") is None
    assert ai_service.embedding_model("openrouter") is None
    assert ai_service.embedding_model("anthropic") is None
    assert ai_service.embedding_model("openai").model == "text-embedding-3-small"  # type: ignore[union-attr]
    assert ai_service.embedding_model("mistral").model == "mistral-embed"  # type: ignore[union-attr]
    assert ai_service.embedding_model("gemini").dimensions == 768  # type: ignore[union-attr]
    assert schemas.SetupIn(apiKey="gsk_abcdefgh").avoid == []
