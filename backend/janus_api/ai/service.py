import os
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from time import monotonic
from typing import Any

import httpx
from cryptography.fernet import InvalidToken
from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.ai import catalog, gateway, schemas
from janus_api.ai.models import AICredential, AIUsage
from janus_api.audit.service import record
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import cipher, now
from janus_api.org.service import lock_workspace, membership


def credential_out(row: AICredential) -> schemas.CredentialOut:
    return schemas.CredentialOut.model_validate(
        {
            "id": str(row.id),
            "provider": row.provider,
            "model": row.model,
            "keyLastFour": row.key_last_four,
            "baseUrl": row.base_url,
            "enabled": row.enabled,
            "createdAt": row.created_at,
            "updatedAt": row.updated_at,
        }
    )


async def list_credentials(db: AsyncSession) -> list[schemas.CredentialOut]:
    rows = await db.scalars(select(AICredential).order_by(AICredential.id))
    return [credential_out(row) for row in rows]


async def put_credential(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    provider: schemas.Provider,
    data: schemas.CredentialPut,
    ip: str,
) -> schemas.CredentialOut:
    await lock_workspace(db, tenant_id, user_id, "ai:manage")
    base_url = str(data.baseUrl).rstrip("/") if data.baseUrl else None
    validate_endpoint(provider, base_url)
    row = await db.scalar(select(AICredential).where(AICredential.provider == provider))
    if row is None:
        if data.apiKey is None:
            raise ApiError("api_key_required", "Provide an API key for this provider.", 422)
        row = AICredential(tenant_id=tenant_id, provider=provider)
        db.add(row)
    if data.apiKey is not None:
        key = data.apiKey.get_secret_value()
        row.secret_encrypted = cipher().encrypt(key.encode()).decode()
        row.key_last_four = key[-4:]
    row.model, row.base_url, row.enabled, row.updated_at = data.model, base_url, data.enabled, now()
    await db.flush()
    await embeddings_changed(db, tenant_id)
    record(
        db,
        "ai.credential_saved",
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        details={"provider": provider, "credential_id": row.id},
    )
    return credential_out(row)


def validate_endpoint(provider: str, base_url: str | None) -> None:
    if provider == "openai_compatible":
        allowed = {str(url).rstrip("/") for url in get_settings().ai_allowed_base_urls}
        if base_url is None or base_url not in allowed:
            raise ApiError(
                "ai_endpoint_not_allowed",
                "This custom AI endpoint is not enabled for this deployment.",
                422,
            )
    elif base_url is not None:
        raise ApiError("invalid_ai_endpoint", "Only custom providers accept a base URL.", 422)


async def get_credential(db: AsyncSession, provider: schemas.Provider) -> AICredential:
    row = await db.scalar(select(AICredential).where(AICredential.provider == provider))
    if row is None:
        raise ApiError("not_found", "AI provider is not configured.", 404)
    return row


async def delete_credential(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    provider: schemas.Provider,
    ip: str,
) -> None:
    await lock_workspace(db, tenant_id, user_id, "ai:manage")
    row = await get_credential(db, provider)
    await db.delete(row)
    await db.flush()
    await embeddings_changed(db, tenant_id)
    record(
        db,
        "ai.credential_deleted",
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        details={"provider": provider},
    )


async def complete(
    db: AsyncSession,
    provider: schemas.Provider,
    messages: list[schemas.Message],
    *,
    feature: str,
    max_tokens: int = 512,
) -> schemas.CompletionOut:
    row = await get_credential(db, provider)
    if not row.enabled:
        raise ApiError("ai_provider_disabled", "This AI provider is disabled.", 409)
    validate_endpoint(provider, row.base_url)
    try:
        key = cipher().decrypt(row.secret_encrypted.encode()).decode()
    except InvalidToken as error:
        raise ApiError(
            "encryption_unavailable", "AI credential cannot be decrypted.", 503
        ) from error
    return await gateway.complete(row, key, messages, feature=feature, max_tokens=max_tokens)


async def complete_with_tools(
    db: AsyncSession,
    provider: schemas.Provider,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    feature: str,
    max_tokens: int = 700,
    tool_choice: str = "auto",
) -> gateway.ToolTurn:
    """One model turn that may ask for tools, with this company's key (see gateway)."""
    row = await get_credential(db, provider)
    if not row.enabled:
        raise ApiError("ai_provider_disabled", "This AI provider is disabled.", 409)
    validate_endpoint(provider, row.base_url)
    try:
        key = cipher().decrypt(row.secret_encrypted.encode()).decode()
    except InvalidToken as error:
        raise ApiError(
            "encryption_unavailable", "AI credential cannot be decrypted.", 503
        ) from error
    return await gateway.complete_with_tools(
        row, key, messages, tools, feature=feature, max_tokens=max_tokens, tool_choice=tool_choice
    )


async def test_connection(db: AsyncSession, provider: schemas.Provider) -> schemas.CompletionOut:
    prompt = Path(__file__).with_name("prompts").joinpath("connection_test.txt").read_text()
    return await complete(
        db,
        provider,
        [schemas.Message(role="user", content=prompt)],
        feature="connection_test",
        max_tokens=64,
    )


async def list_usage(
    db: AsyncSession, after_id: int, limit: int, *, newest: bool = False
) -> list[schemas.UsageOut]:
    query = (
        select(AIUsage).order_by(AIUsage.id.desc())
        if newest
        else select(AIUsage).where(AIUsage.id > after_id).order_by(AIUsage.id)
    )
    rows = await db.scalars(query.limit(limit))
    return [gateway.usage_out(row) for row in rows]


async def spent_since(db: AsyncSession, feature: str, since: datetime) -> Decimal:
    """What one feature has cost this company since a moment, in US dollars, as priced by the
    provider's published rates. Calls whose price is unknown count as nothing."""
    total = await db.scalar(
        select(func.coalesce(func.sum(AIUsage.cost_usd), 0)).where(
            AIUsage.feature == feature, AIUsage.created_at >= since
        )
    )
    return Decimal(total or 0)


async def converse(
    db: AsyncSession,
    provider: schemas.Provider,
    system: str,
    turns: list[tuple[str, str]],
    *,
    feature: str,
    max_tokens: int = 700,
) -> schemas.CompletionOut:
    """One answer from this company's model: a system prompt, then (role, text) turns, the last
    from the user. For other modules, which do not build provider messages themselves."""
    messages = [schemas.Message(role="system", content=system)]
    messages += [
        schemas.Message(role="user" if r == "user" else "assistant", content=t) for r, t in turns
    ]
    return await complete(db, provider, messages, feature=feature, max_tokens=max_tokens)


async def save_key(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    provider: str,
    fields: dict[str, object],
    ip: str,
) -> schemas.CredentialOut:
    """Saves a provider's model and key for this company from plain fields, for other modules;
    the same checks as the AI settings apply."""
    if provider not in catalog.PROVIDERS:
        raise ApiError("not_found", "Unknown AI provider.", 404)
    try:
        data = schemas.CredentialPut.model_validate(fields)
    except ValidationError as error:
        message = error.errors()[0].get("msg", "Invalid AI settings.")
        raise ApiError("invalid_ai_settings", str(message), 422) from None
    return await put_credential(db, tenant_id, user_id, provider, data, ip)  # type: ignore[arg-type]


def free_providers() -> tuple[catalog.FreeProvider, ...]:
    """Providers that give a free API key, for other modules to offer."""
    return catalog.FREE


def providers() -> tuple[str, ...]:
    return catalog.PROVIDERS


async def credential_to_move(db: AsyncSession, provider: str) -> tuple[str, str, str | None]:
    """The company's model, key and endpoint for one provider, decrypted, so another company can
    keep the same key. For moving a key between companies only; never sent to a browser."""
    row = await get_credential(db, provider)  # type: ignore[arg-type]
    try:
        key = cipher().decrypt(row.secret_encrypted.encode()).decode()
    except InvalidToken as error:
        raise ApiError(
            "encryption_unavailable", "AI credential cannot be decrypted.", 503
        ) from error
    return row.model, key, row.base_url


async def has_credential(db: AsyncSession, provider: str) -> bool:
    return (
        await db.scalar(select(AICredential.id).where(AICredential.provider == provider))
    ) is not None


async def converse_with_key(
    tenant_id: int,
    provider: str,
    model: str,
    key: str,
    system: str | None,
    turns: list[tuple[str, str]],
    *,
    feature: str,
    max_tokens: int = 700,
) -> schemas.CompletionOut:
    """One answer from a key that is not a company's own, such as the Portfolio's, recorded in the
    company's AI usage like its own calls. A built-in provider only, at its official endpoint."""
    if provider not in catalog.PROVIDERS or provider == "openai_compatible":
        raise ApiError("not_found", "Unknown AI provider.", 404)
    credential = AICredential(tenant_id=tenant_id, provider=provider, model=model, base_url=None)
    messages = [schemas.Message(role="system", content=system)] if system else []
    messages += [
        schemas.Message(role="user" if r == "user" else "assistant", content=t) for r, t in turns
    ]
    return await gateway.complete(credential, key, messages, feature=feature, max_tokens=max_tokens)


def connection_test_prompt() -> str:
    return Path(__file__).with_name("prompts").joinpath("connection_test.txt").read_text()


# OpenRouter's free models change often, so the list is read from its public catalog (no key
# needed) and kept for an hour; the built-in examples stand in when it cannot be reached.
_live: dict[str, tuple[float, list[str]]] = {}


async def free_models(provider: str) -> list[str]:
    """The provider's free models as it lists them now, or the built-in examples."""
    fallback = next((list(item.models) for item in catalog.FREE if item.provider == provider), [])
    if provider != "openrouter":
        return fallback
    cached = _live.get(provider)
    if cached and monotonic() - cached[0] < 3600:
        return cached[1]
    try:
        async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
            response = await client.get("https://openrouter.ai/api/v1/models")
        found = sorted(
            item["id"]
            for item in response.json()["data"]
            if str(item.get("id", "")).endswith(":free")
        )
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return fallback
    if not found:
        return fallback
    # The examples Janus suggests, where still free, first; then the rest.
    ordered = [item for item in fallback if item in found] + [
        item for item in found if item not in fallback
    ]
    _live[provider] = (monotonic(), ordered)
    return ordered


# ── Embeddings: semantic knowledge search with the company's own key ──


@dataclass
class EmbedChoice:
    """The company's key and model for embeddings. `tag` names the vectors it makes; vectors of
    another tag are never compared with them."""

    credential: AICredential
    key: str
    model: str
    dimensions: int | None
    min_similarity: float

    @property
    def tag(self) -> str:
        return f"{self.credential.provider}:{self.model}:{self.dimensions or 0}"[:120]


def embedding_model(provider: str) -> catalog.Embedding | None:
    """The provider's embedding model, if it has one Janus can use."""
    if provider == "openai_compatible":
        model = os.environ.get("JANUS_AI_COMPATIBLE_EMBEDDING_MODEL", "").strip()
        return catalog.Embedding(model, None, 0.5, free=True) if model else None
    return catalog.EMBEDDINGS.get(provider)


async def embedding_choice(db: AsyncSession) -> EmbedChoice | None:
    """The first enabled key whose provider gives embeddings, or None: search stays keyword
    and fuzzy only. Groq, Cerebras and OpenRouter free keys have none (ai.catalog)."""
    rows = await db.scalars(
        select(AICredential).where(AICredential.enabled).order_by(AICredential.id)
    )
    for row in rows:
        found = embedding_model(row.provider)
        if found is None:
            continue
        try:
            validate_endpoint(row.provider, row.base_url)
            key = cipher().decrypt(row.secret_encrypted.encode()).decode()
        except (ApiError, InvalidToken):
            continue
        return EmbedChoice(row, key, found.model, found.dimensions, found.min_similarity)
    return None


async def embed(choice: EmbedChoice, texts: list[str], *, feature: str) -> list[list[float]]:
    """Vectors for the texts, batched to the provider's limit, each call in AI usage."""
    out: list[list[float]] = []
    for start in range(0, len(texts), gateway.EMBED_BATCH):
        out += await gateway.embed(
            choice.credential,
            choice.key,
            choice.model,
            texts[start : start + gateway.EMBED_BATCH],
            feature=feature,
            dimensions=choice.dimensions,
        )
    return out


async def embeddings_changed(db: AsyncSession, tenant_id: int) -> None:
    """A key was added, changed or removed: the worker checks every source again, and embeds
    only what the current embedding model has not (knowledge/embed.py)."""
    await db.execute(
        text(
            "UPDATE knowledge_sources SET embed_state = 'pending', embed_attempts = 0,"
            " embed_claimed_at = NULL, embed_error = NULL"
            " WHERE tenant_id = :t AND embed_state <> 'pending'"
        ),
        {"t": tenant_id},
    )


# ── Guided setup: list the provider's models for this key, pick one that answers ──

# Not chat models, by name: speech, images, embeddings, moderation and guard models.
NOT_CHAT = re.compile(
    r"whisper|tts|speech|transcri|audio|orpheus|embed|guard|safeguard|moderation|ocr|imagen|"
    r"image-|veo|realtime|-live|aqa|robotics|computer-use|rerank|voxtral",
    re.I,
)
SETUP_TRIES = 3


@dataclass
class Listed:
    models: list[schemas.ModelInfo]
    by_provider: bool


def _order(provider: str, found: list[schemas.ModelInfo]) -> list[schemas.ModelInfo]:
    """Janus's preferred free models first (where the provider still offers them), then the
    provider's "-latest" names, then the rest by name."""
    item = catalog.free(provider)
    preferred = list(item.models) if item else []
    by_id = {m.id: m for m in found}
    first = [by_id[name] for name in preferred if name in by_id]
    rest = sorted(
        (m for m in found if m.id not in preferred),
        key=lambda m: (not m.id.endswith("-latest"), m.id),
    )
    return (first + rest)[:80]


def _catalog_models(provider: str) -> list[schemas.ModelInfo]:
    item = catalog.free(provider)
    return [
        schemas.ModelInfo(id=m, tools=catalog.takes_tools(provider, m))
        for m in (item.models if item else ())
    ]


async def _ask_models(provider: str, key: str, base_url: str | None) -> httpx.Response:
    async with httpx.AsyncClient(timeout=10, trust_env=False, follow_redirects=False) as client:
        if provider == "gemini":
            return await client.get(
                f"{gateway.BASE_URLS['gemini']}/models",
                params={"pageSize": 200},
                headers={"x-goog-api-key": key},
            )
        if provider == "anthropic":
            return await client.get(
                f"{gateway.BASE_URLS['anthropic']}/v1/models",
                headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
            )
        url = base_url or catalog.COMPATIBLE.get(provider) or gateway.BASE_URLS[provider]
        return await client.get(f"{url}/models", headers={"Authorization": f"Bearer {key}"})


def _model_info(provider: str, raw: dict[str, Any]) -> schemas.ModelInfo | None:
    """One listed model, if it is a chat model this key can use; None otherwise."""
    name = str(raw.get("name" if provider == "gemini" else "id") or "").removeprefix("models/")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}", name) or NOT_CHAT.search(name):
        return None
    if raw.get("active") is False:  # Groq marks the models it no longer serves.
        return None
    tools = catalog.takes_tools(provider, name)
    if provider == "gemini":
        if "generateContent" not in (raw.get("supportedGenerationMethods") or []):
            return None
    elif provider == "openrouter":
        if not name.endswith(":free"):
            return None
        tools = "tools" in (raw.get("supported_parameters") or [])
    elif provider == "mistral":
        caps = raw.get("capabilities") or {}
        if caps.get("completion_chat") is False or raw.get("deprecation"):
            return None
        if "function_calling" in caps:
            tools = bool(caps["function_calling"])
    return schemas.ModelInfo(id=name, tools=tools)


async def provider_models(provider: str, key: str, base_url: str | None) -> Listed:
    """The chat models the provider offers this key now, in Janus's preferred order; the
    built-in list when the provider cannot be asked. A rejected key is an error."""
    try:
        response = await _ask_models(provider, key, base_url)
    except (httpx.HTTPError, KeyError):
        return Listed(_catalog_models(provider), False)
    if response.status_code in (401, 403):
        raise ApiError(
            "ai_authentication_failed",
            "The provider rejected the API key. Check it was copied whole and is still active.",
            502,
        )
    try:
        body = response.json()
        items = body.get("models") if provider == "gemini" else body.get("data")
    except (ValueError, AttributeError):
        items = None
    if response.status_code != 200 or not isinstance(items, list):
        return Listed(_catalog_models(provider), False)
    found = [
        info
        for raw in items
        if isinstance(raw, dict) and (info := _model_info(provider, raw)) is not None
    ]
    if not found:
        return Listed(_catalog_models(provider), False)
    return Listed(_order(provider, found), True)


def _hint(provider: str, model: str) -> tuple[bool, str | None, str | None]:
    """Whether the free limits are tight for this model, the lighter model to suggest, and the
    honest words for it, from the provider's published limits (ai.catalog)."""
    item = catalog.free(provider)
    if item is None or not catalog.tight(provider, model):
        return False, None, None
    tokens, requests = catalog.free_limits(provider, model)
    lighter = item.lighter if item.lighter and item.lighter != model else None
    if tokens is not None and tokens < catalog.TIGHT_TOKENS_PER_MINUTE:
        limit = f"{tokens:,} tokens a minute"
    else:
        limit = f"{requests} requests a minute"
    words = (
        f"{item.name}'s free tier allows {limit} for {model}. A Janus Intelligence question"
        " sends the records behind it (often 3,000 to 6,000 tokens), so a few quick questions"
        " in a row may wait a minute for the limit to reset."
    )
    if lighter:
        words += f" {lighter} is smaller and faster, and answers sooner within the limits."
    return True, lighter, words


async def setup(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    provider: schemas.Provider,
    data: schemas.SetupIn,
    ip: str,
) -> schemas.SetupOut:
    """Turns AI on with one key: lists the provider's models for it, tries the chosen model or
    the preferred ones in order until one answers, and saves the key with that model. A key the
    provider rejects is never saved. Needs ai:manage; audited like a saved key."""
    # The workspace is NOT locked while the provider is called: each trial records its usage on
    # its own connection, which would wait for that lock forever (and so would every request for
    # this company). The lock is taken when the key is saved, after the trials.
    _, role = await membership(db, user_id, tenant_id)
    if "ai:manage" not in role.permissions and "*" not in role.permissions:
        raise ApiError("forbidden", "You do not have permission for this action.", 403)
    saved = await db.scalar(select(AICredential).where(AICredential.provider == provider))
    if data.apiKey is not None:
        key = data.apiKey.get_secret_value()
        base_url = saved.base_url if saved is not None else None
    elif saved is not None:
        _, key, base_url = await credential_to_move(db, provider)
    else:
        raise ApiError("api_key_required", "Paste the provider's API key first.", 422)
    validate_endpoint(provider, base_url)
    listed = await provider_models(provider, key, base_url)
    avoid = set(data.avoid)
    candidates = ([data.model] if data.model else []) + [
        m.id for m in listed.models if m.id not in avoid and m.id != data.model
    ]
    if not candidates:
        raise ApiError(
            "ai_no_models", "The provider lists no chat models for this key. Type one by name.", 422
        )
    tried: list[schemas.Tried] = []
    picked: str | None = None
    prompt = connection_test_prompt()
    for model in candidates[: 1 if data.model else SETUP_TRIES]:
        trial = AICredential(tenant_id=tenant_id, provider=provider, model=model, base_url=base_url)
        try:
            await gateway.complete(
                trial,
                key,
                [schemas.Message(role="user", content=prompt)],
                feature="connection_test",
                max_tokens=64,
            )
        except ApiError as error:
            # A wrong key or missing billing fails every model: said at once, nothing saved.
            if error.code in ("ai_authentication_failed", "ai_billing"):
                raise
            tried.append(schemas.Tried(model=model, error=error.message))
            continue
        picked = model
        break
    if picked is None:
        names = ", ".join(t.model for t in tried)
        raise ApiError(
            "ai_no_working_model",
            f"Janus tried {names} and none answered. {tried[-1].error}",
            502,
        )
    credential = await put_credential(
        db,
        tenant_id,
        user_id,
        provider,
        schemas.CredentialPut(model=picked, apiKey=data.apiKey, baseUrl=base_url, enabled=True),
        ip,
    )
    record(
        db,
        "ai.model_picked",
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        details={
            "provider": provider,
            "model": picked,
            "tried": ", ".join(t.model for t in tried),
            "listed_by": "provider" if listed.by_provider else "catalog",
        },
    )
    info = catalog.free(provider)
    tight, lighter, hint = _hint(provider, picked)
    return schemas.SetupOut(
        credential=credential,
        model=picked,
        listedBy="provider" if listed.by_provider else "catalog",
        models=listed.models,
        tried=tried,
        tools=next((m.tools for m in listed.models if m.id == picked), None),
        limits=info.limits if info else None,
        limitsUrl=(info.limits_url or info.models_url) if info else None,
        tight=tight,
        lighter=lighter,
        hint=hint,
        embeddings=embedding_model(provider) is not None,
    )


async def status(db: AsyncSession, can_manage: bool) -> schemas.StatusOut:
    """Whether AI is on, with which model, and whether the provider retired that model (its
    last call failed with ai_model_not_found), for every AI surface's card."""
    row = await db.scalar(
        select(AICredential).where(AICredential.enabled).order_by(AICredential.id).limit(1)
    )
    if row is None:
        return schemas.StatusOut(
            on=False, provider=None, model=None, canManage=can_manage, problem=None, semantic=False
        )
    last = await db.scalar(
        select(AIUsage)
        .where(
            AIUsage.provider == row.provider,
            AIUsage.model == row.model,
            AIUsage.status != "pending",
        )
        .order_by(AIUsage.id.desc())
        .limit(1)
    )
    problem = None
    if last is not None and last.status == "failed" and last.error_code == "ai_model_not_found":
        problem = schemas.Problem(
            code="model_retired",
            provider=row.provider,
            model=row.model,
            message=(
                f"{row.model} is not offered by the provider any more (retired or renamed)."
                " Pick another model; Janus can switch to a working one in one click."
            ),
        )
    return schemas.StatusOut(
        on=True,
        provider=row.provider,
        model=row.model,
        canManage=can_manage,
        problem=problem,
        semantic=await embedding_choice(db) is not None,
    )
