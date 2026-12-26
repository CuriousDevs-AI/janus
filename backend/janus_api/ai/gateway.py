import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from decimal import Decimal
from time import monotonic
from typing import Any

import httpx
import litellm
from litellm.exceptions import (
    APIConnectionError,
    AuthenticationError,
    BadRequestError,
    NotFoundError,
    PaymentRequiredError,
    PermissionDeniedError,
    RateLimitError,
    ServiceUnavailableError,
    Timeout,
)
from litellm.llms.custom_httpx.http_handler import AsyncHTTPHandler
from openai import AsyncOpenAI

from janus_api.ai import catalog, schemas
from janus_api.ai.models import AICredential, AIUsage
from janus_api.core.db import session_factory
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.core.tenancy import set_context

# Credentials and prompts must never enter SDK debug output or callbacks.
litellm.suppress_debug_info = True
litellm.turn_off_message_logging = True
logging.getLogger("LiteLLM").disabled = True

BASE_URLS = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
}


def usage_out(row: AIUsage) -> schemas.UsageOut:
    return schemas.UsageOut(
        id=str(row.id),
        tenantId=str(row.tenant_id),
        date=row.created_at,
        provider=row.provider,
        model=row.model,
        feature=row.feature,
        status=row.status,
        inputTokens=row.input_tokens,
        outputTokens=row.output_tokens,
        units=row.total_tokens,
        costUsd=row.cost_usd,
        costEstimated=row.cost_usd is not None,
        errorCode=row.error_code,
        errorDetail=row.error_detail,
        latencyMs=row.latency_ms,
        finishedAt=row.finished_at,
    )


async def provider_call(
    credential: AICredential,
    key: str,
    messages: list[schemas.Message] | list[dict[str, Any]],
    max_tokens: int,
    **extra: Any,
) -> litellm.ModelResponse:
    """One call to the provider. `extra` carries tool definitions (tools=, tool_choice=) for
    complete_with_tools; LiteLLM turns them into each provider's own format."""
    provider = credential.provider if credential.provider in ("anthropic", "gemini") else "openai"
    base_url = (
        credential.base_url
        or catalog.COMPATIBLE.get(credential.provider)
        or BASE_URLS[credential.provider]
    )
    client: AsyncOpenAI | AsyncHTTPHandler
    if provider == "openai":
        client = AsyncOpenAI(
            api_key=key,
            base_url=base_url,
            max_retries=0,
            http_client=httpx.AsyncClient(follow_redirects=False, trust_env=False),
        )
    else:
        client = AsyncHTTPHandler(timeout=30, follow_redirects=False, ssl_verify=True)
    try:
        async with asyncio.timeout(35):
            response = await litellm.acompletion(
                model=f"{provider}/{credential.model}",
                custom_llm_provider=provider,
                api_key=key,
                api_base=base_url,
                client=client,
                messages=[m if isinstance(m, dict) else m.model_dump() for m in messages],
                max_tokens=max_tokens,
                timeout=30,
                num_retries=0,
                stream=False,
                caching=False,
                **extra,
            )
        if not isinstance(response, litellm.ModelResponse):
            raise ApiError("ai_invalid_response", "The provider returned an invalid response.", 502)
        return response
    finally:
        await client.close()


def capture_usage(row: AIUsage, response: litellm.ModelResponse) -> None:
    """Adds one response's tokens and price to the call's record (a retry after a cut-off answer
    is the same call, so its tokens are added, not replaced)."""
    usage = response.model_dump().get("usage")
    if not isinstance(usage, dict):
        return
    counts = [usage.get(key) for key in ("prompt_tokens", "completion_tokens", "total_tokens")]
    if not all(type(count) is int and 0 <= count < 2**63 for count in counts):
        return
    if counts[2] == 0:
        return  # Some compatible providers omit usage; the SDK supplies zero defaults.
    used, made, total = (int(count or 0) for count in counts)
    row.input_tokens = (row.input_tokens or 0) + used
    row.output_tokens = (row.output_tokens or 0) + made
    row.total_tokens = (row.total_tokens or 0) + total
    if row.provider not in BASE_URLS:
        return  # A custom deployment's prices cannot be inferred from its model name.
    try:
        amount = litellm.completion_cost(
            completion_response=response, model=f"{row.provider}/{row.model}"
        )
        cost = Decimal(str(amount))
        if cost.is_finite() and 0 <= cost < 10**10:
            row.cost_usd = ((row.cost_usd or Decimal(0)) + cost).quantize(Decimal("0.0000000001"))
    except Exception:
        pass  # Unknown model prices remain NULL; successful calls still return their output.


MAX_OUTPUT = 4096


def _choice(response: litellm.ModelResponse) -> tuple[dict[str, Any], str | None]:
    """The first choice's message and why it stopped ("length": the output limit was reached)."""
    choice = response.model_dump()["choices"][0]
    return choice.get("message") or {}, choice.get("finish_reason")


def _empty(finish: str | None, limit: int) -> ApiError:
    cut = f" (it stopped at the {limit}-token output limit)" if finish == "length" else ""
    return ApiError("ai_empty_response", f"The provider returned no text{cut}.", 502)


def _failed(row: AIUsage, error: Exception) -> ApiError:
    safe = provider_error(error)
    row.status, row.error_code = "failed", safe.code
    row.error_detail = (
        (_reason(error) if not isinstance(error, ApiError) else "") or safe.message
    )[:300]
    return safe


def _reason(error: Exception) -> str:
    """The provider's own words, without LiteLLM's prefixes, short, and with nothing like a key."""
    text = str(getattr(error, "message", None) or error)
    # Some providers (Google) answer in JSON: their own "message" is the part worth reading.
    found = re.search(r'"message"\s*:\s*"((?:[^"\\]|\\.)*)"', text)
    if found:
        text = found.group(1)
    text = re.sub(r"^(litellm\.)?\w+Error:\s*", "", text)
    text = re.sub(r"^(\w+Error:\s*)?\w*Exception\s*-\s*", "", text)
    text = re.sub(r"(sk|rk|gsk|csk|nvapi|hf|ghp|github_pat)[-_][A-Za-z0-9_-]{8,}", "[key]", text)
    return text.strip().splitlines()[0][:180] if text.strip() else ""


class RateLimited(ApiError):
    """The provider refused the call for now. `retry_after`: the seconds it asks to wait, when it
    said (a per-minute limit says seconds, a daily one can say many minutes)."""

    def __init__(self, retry_after: float | None):
        super().__init__("ai_rate_limited", "The provider's rate or usage limit was reached.", 429)
        self.retry_after = retry_after


def _retry_after(error: RateLimitError) -> float | None:
    # LiteLLM keeps the provider's headers here for some providers, on the response for others.
    kept = getattr(error, "litellm_response_headers", None) or error.response.headers
    try:
        seconds = float(kept.get("retry-after"))
    except (TypeError, ValueError):
        return None  # Not said, or said as a date.
    return seconds if 0 <= seconds < 10**6 else None


def provider_error(error: Exception) -> ApiError:
    """What went wrong, in words a person can act on. Providers answer a wrong key or model in
    different ways (Groq says 400 "Invalid API Key"), so the reason is read, not only the type."""
    if isinstance(error, ApiError):
        return error
    reason = _reason(error)
    lowered = reason.lower()
    if isinstance(error, (AuthenticationError, PermissionDeniedError)) or any(
        word in lowered
        for word in ("api key", "api_key", "authentication", "unauthorized", "auth header")
    ):
        return ApiError(
            "ai_authentication_failed",
            "The provider rejected the API key. Check it was copied whole and is still active.",
            502,
        )
    if isinstance(error, NotFoundError) or (
        "model" in lowered
        and any(
            word in lowered
            for word in (
                "not found",
                "does not exist",
                "not a valid model",
                "decommissioned",
                "no endpoints",
                "not supported",
                "unknown model",
            )
        )
    ):
        return ApiError(
            "ai_model_not_found",
            # Providers retire models often (Groq's Llama models, Aug 2026): the person is told
            # to pick another, and Settings → AI offers a one-click switch (ai.service.setup).
            "This model is not offered by the provider any more (it was retired or renamed)."
            " Pick another model in Settings → AI; Janus can switch to a working one for you."
            + (f" It said: {reason}" if reason else ""),
            502,
        )
    if isinstance(error, PaymentRequiredError) or "credit" in lowered or "billing" in lowered:
        return ApiError(
            "ai_billing", "The provider wants credit or billing set up on this key first.", 402
        )
    if isinstance(error, ServiceUnavailableError) or any(
        word in lowered for word in ("high demand", "overloaded", "unavailable", "try again later")
    ):
        return ApiError(
            "ai_busy",
            "The provider is busy with this model right now. Try again shortly, or pick another.",
            503,
        )
    if isinstance(error, RateLimitError):
        return RateLimited(_retry_after(error))
    if isinstance(error, (TimeoutError, Timeout)):
        return ApiError("ai_timeout", "The provider did not respond in time.", 504)
    if isinstance(error, APIConnectionError):
        return ApiError("ai_unreachable", "The provider could not be reached.", 502)
    if isinstance(error, BadRequestError) and reason:
        return ApiError("ai_provider_error", f"The provider refused the request: {reason}", 502)
    return ApiError(
        "ai_provider_error", "The AI request failed. Check the provider and model settings.", 502
    )


async def finish_usage(row: AIUsage) -> None:
    # Separate commits preserve the call record if the caller's transaction rolls back.
    async with session_factory()() as db, db.begin():
        await set_context(db, tenant_id=row.tenant_id)
        await db.merge(row)


async def complete(
    credential: AICredential,
    key: str,
    messages: list[schemas.Message],
    *,
    feature: str,
    max_tokens: int,
) -> schemas.CompletionOut:
    if (
        not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", feature)
        or not 1 <= max_tokens <= 4096
        or not 1 <= len(messages) <= 20
        or sum(len(m.content) for m in messages) > 64000
    ):
        raise ApiError("invalid_ai_request", "Invalid AI request limits or feature.", 422)
    row = AIUsage(
        tenant_id=credential.tenant_id,
        provider=credential.provider,
        model=credential.model,
        feature=feature,
    )
    async with session_factory()() as db, db.begin():
        await set_context(db, tenant_id=row.tenant_id)
        db.add(row)
        await db.flush()
    started = monotonic()
    try:
        limit = max_tokens
        while True:
            response = await provider_call(credential, key, messages, limit)
            capture_usage(row, response)
            message, finish = _choice(response)
            value = message.get("content")
            value = value if isinstance(value, str) else ""
            # A reasoning model can spend the whole limit thinking, or be cut off mid-answer:
            # asked once more with room to finish.
            if finish == "length" and limit < MAX_OUTPUT:
                limit = min(limit * 2, MAX_OUTPUT)
                continue
            break
        if not value.strip():
            raise _empty(finish, limit)
        row.status = "succeeded"
    except asyncio.CancelledError:
        row.status, row.error_code = "failed", "request_cancelled"
        raise
    except Exception as error:
        raise _failed(row, error) from None
    finally:
        row.latency_ms = round((monotonic() - started) * 1000)
        row.finished_at = now()
        await asyncio.shield(finish_usage(row))
    return schemas.CompletionOut(text=value, usage=usage_out(row))


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ToolTurn:
    """What the model said back: text, or tools it wants run (or both)."""

    text: str
    calls: list[ToolCall] = field(default_factory=list)
    usage: schemas.UsageOut | None = None


TOOL_ROLES = ("system", "user", "assistant", "tool")


def _tool_calls(message: dict[str, Any]) -> list[ToolCall]:
    calls: list[ToolCall] = []
    for raw in message.get("tool_calls") or []:
        if not isinstance(raw, dict):
            continue
        function = raw.get("function") or {}
        name = function.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[a-z_]{1,40}", name):
            continue
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments or "{}")
            except ValueError:
                arguments = {}
        calls.append(
            ToolCall(
                id=str(raw.get("id") or f"call_{len(calls)}")[:80],
                name=name,
                arguments=arguments if isinstance(arguments, dict) else {},
            )
        )
    return calls[:8]


async def complete_with_tools(
    credential: AICredential,
    key: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    feature: str,
    max_tokens: int,
    tool_choice: str = "auto",
) -> ToolTurn:
    """One model turn that may ask for tools (OpenAI's tool format, which LiteLLM converts for
    Anthropic, Gemini and the compatible providers). Same limits, timeouts, usage record and error
    words as complete(); running the tools is the caller's job."""
    size = sum(len(json.dumps(m, default=str)) for m in messages)
    if (
        not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", feature)
        or not 1 <= max_tokens <= 4096
        or not 1 <= len(messages) <= 40
        or not 1 <= len(tools) <= 20
        or size > 64000
        or any(not isinstance(m, dict) or m.get("role") not in TOOL_ROLES for m in messages)
    ):
        raise ApiError("invalid_ai_request", "Invalid AI request limits or feature.", 422)
    row = AIUsage(
        tenant_id=credential.tenant_id,
        provider=credential.provider,
        model=credential.model,
        feature=feature,
    )
    async with session_factory()() as db, db.begin():
        await set_context(db, tenant_id=row.tenant_id)
        db.add(row)
        await db.flush()
    started = monotonic()
    try:
        limit = max_tokens
        while True:
            response = await provider_call(
                credential, key, messages, limit, tools=tools, tool_choice=tool_choice
            )
            capture_usage(row, response)
            message, finish = _choice(response)
            text = message.get("content")
            text = text if isinstance(text, str) else ""
            calls = _tool_calls(message)
            if finish == "length" and limit < MAX_OUTPUT:
                limit = min(limit * 2, MAX_OUTPUT)
                continue
            break
        if not calls and not text.strip():
            raise _empty(finish, limit)
        row.status = "succeeded"
    except asyncio.CancelledError:
        row.status, row.error_code = "failed", "request_cancelled"
        raise
    except Exception as error:
        raise _failed(row, error) from None
    finally:
        row.latency_ms = round((monotonic() - started) * 1000)
        row.finished_at = now()
        await asyncio.shield(finish_usage(row))
    return ToolTurn(text=text, calls=calls, usage=usage_out(row))


EMBED_BATCH = 64
EMBED_CHARS = 8000


def _field(item: Any, name: str) -> Any:
    """A field of one embedding: a dict from some providers, an object from others."""
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


def _unit(vector: list[float]) -> list[float]:
    """The vector scaled to length 1, so a dot product is the cosine similarity."""
    size = sum(v * v for v in vector) ** 0.5
    return [v / size for v in vector] if size else vector


async def embed(
    credential: AICredential,
    key: str,
    model: str,
    texts: list[str],
    *,
    feature: str,
    dimensions: int | None = None,
) -> list[list[float]]:
    """Embeds up to EMBED_BATCH texts in one provider call, recorded in AI usage like a chat call
    (feature knowledge_embed or knowledge_search). Vectors come back scaled to length 1."""
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", feature) or not 1 <= len(texts) <= EMBED_BATCH:
        raise ApiError("invalid_ai_request", "Invalid AI request limits or feature.", 422)
    provider = "gemini" if credential.provider == "gemini" else "openai"
    base_url = (
        None
        if provider == "gemini"
        else credential.base_url
        or catalog.COMPATIBLE.get(credential.provider)
        or BASE_URLS[credential.provider]
    )
    row = AIUsage(
        tenant_id=credential.tenant_id, provider=credential.provider, model=model, feature=feature
    )
    async with session_factory()() as db, db.begin():
        await set_context(db, tenant_id=row.tenant_id)
        db.add(row)
        await db.flush()
    started = monotonic()
    extra: dict[str, Any] = {}
    if provider == "openai":
        # As for chat calls: no proxy from the environment, no redirects, no SDK retries.
        extra["client"] = AsyncOpenAI(
            api_key=key,
            base_url=base_url,
            max_retries=0,
            http_client=httpx.AsyncClient(follow_redirects=False, trust_env=False),
        )
    try:
        async with asyncio.timeout(35):
            response = await litellm.aembedding(
                model=f"{provider}/{model}",
                custom_llm_provider=provider,
                input=[t[:EMBED_CHARS] or " " for t in texts],
                api_key=key,
                api_base=base_url,
                dimensions=dimensions,
                timeout=30,
                num_retries=0,
                caching=False,
                **extra,
            )
        data = sorted(response.data, key=lambda item: _field(item, "index") or 0)
        vectors = [_unit([float(v) for v in _field(item, "embedding") or []]) for item in data]
        if len(vectors) != len(texts) or any(not v for v in vectors):
            raise ApiError("ai_invalid_response", "The provider returned no embeddings.", 502)
        usage = getattr(response, "usage", None)
        used = getattr(usage, "prompt_tokens", None) or getattr(usage, "total_tokens", None)
        if type(used) is int and 0 <= used < 2**63:
            row.input_tokens, row.output_tokens, row.total_tokens = used, 0, used
        if credential.provider in BASE_URLS:
            try:
                cost = Decimal(
                    str(litellm.completion_cost(completion_response=response, model=model))
                )
                if cost.is_finite() and 0 <= cost < 10**10:
                    row.cost_usd = cost.quantize(Decimal("0.0000000001"))
            except Exception:
                pass  # Unknown prices stay NULL.
        row.status = "succeeded"
    except asyncio.CancelledError:
        row.status, row.error_code = "failed", "request_cancelled"
        raise
    except Exception as error:
        raise _failed(row, error) from None
    finally:
        if "client" in extra:
            await extra["client"].close()
        row.latency_ms = round((monotonic() - started) * 1000)
        row.finished_at = now()
        await asyncio.shield(finish_usage(row))
    return vectors


# ── Speech to text (call recordings, janus_api/callintel) ──
# Per minute of audio where the provider bills by the minute and Janus knows the price. Groq and
# other compatible providers keep an empty cost, as their chat calls do.
TRANSCRIBE_USD_PER_MINUTE = {
    "whisper-1": Decimal("0.006"),
    "gpt-4o-mini-transcribe": Decimal("0.003"),
}
TRANSCRIBE_MAX_BYTES = 24 * 1024 * 1024


@dataclass
class Transcript:
    text: str
    language: str | None
    duration: float | None
    segments: list[dict[str, Any]]


def _field(item: Any, key: str) -> Any:
    return item.get(key) if isinstance(item, dict) else getattr(item, key, None)


def _segments(
    raw: Any, text: str, duration: float | None, words: Any = None
) -> list[dict[str, Any]]:
    """Segments with times. Where the model gives word times, each segment is tightened to its
    first and last word, so silence on one side of a two-channel call is not counted as talk.
    A segment Whisper itself thinks is silence, or one with no words in it, is a made-up line
    (Whisper's "the" or "thank you" in silence) and is left out."""
    timed: list[tuple[float, float]] = []
    for w in words or []:
        ws, we = _field(w, "start"), _field(w, "end")
        if isinstance(ws, (int, float)) and isinstance(we, (int, float)):
            timed.append((float(ws), float(we)))
    out: list[dict[str, Any]] = []
    for item in raw or []:
        said, start, end = _field(item, "text"), _field(item, "start"), _field(item, "end")
        if not isinstance(said, str) or not said.strip():
            continue
        if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
            continue
        start, end = float(start), float(max(end, start))
        silent = _field(item, "no_speech_prob")
        unsure = _field(item, "avg_logprob")
        if (
            isinstance(silent, (int, float))
            and silent >= 0.6
            and (not isinstance(unsure, (int, float)) or unsure <= -0.5)
        ):
            continue
        if timed:
            inside = [(ws, we) for ws, we in timed if ws >= start - 0.1 and we <= end + 0.1]
            if not inside:
                continue
            start, end = inside[0][0], max(inside[-1][1], inside[0][0])
        out.append({"start": start, "end": end, "text": said.strip()})
    if not out and not timed and text.strip():
        # A model without timestamps: the whole text as one passage.
        out.append({"start": 0.0, "end": float(duration or 0), "text": text.strip()})
    return out


async def transcribe(
    credential: AICredential,
    key: str,
    model: str,
    audio: bytes,
    filename: str,
    *,
    feature: str,
    language: str | None = None,
    prompt: str | None = None,
) -> Transcript:
    """One piece of audio to text in the language it was spoken (never translated), with
    timestamps where the model gives them. Recorded in AI usage like a chat call, with the same
    no-redirect, no-retry client and the same error words as complete()."""
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", feature) or not (
        0 < len(audio) <= TRANSCRIBE_MAX_BYTES
    ):
        raise ApiError("invalid_ai_request", "Invalid AI request limits or feature.", 422)
    base_url = (
        credential.base_url
        or catalog.COMPATIBLE.get(credential.provider)
        or BASE_URLS.get(credential.provider)
    )
    if credential.provider in ("anthropic", "gemini") or not base_url:
        raise ApiError("ai_no_speech", "This provider has no speech-to-text in Janus.", 422)
    row = AIUsage(
        tenant_id=credential.tenant_id, provider=credential.provider, model=model, feature=feature
    )
    async with session_factory()() as db, db.begin():
        await set_context(db, tenant_id=row.tenant_id)
        db.add(row)
        await db.flush()
    started = monotonic()
    client = AsyncOpenAI(
        api_key=key,
        base_url=base_url,
        max_retries=0,
        http_client=httpx.AsyncClient(follow_redirects=False, trust_env=False),
    )
    verbose = model != "gpt-4o-mini-transcribe"  # The 4o models answer text only.
    data: dict[str, Any] = {}
    try:
        async with asyncio.timeout(185):
            response = await litellm.atranscription(
                model=f"openai/{model}",
                custom_llm_provider="openai",
                file=(filename, audio),
                api_key=key,
                api_base=base_url,
                client=client,
                language=language,
                prompt=prompt,
                response_format="verbose_json" if verbose else "json",
                timestamp_granularities=["segment", "word"] if verbose else None,
                timeout=180,
                max_retries=0,
            )
        dumped = response.model_dump() if hasattr(response, "model_dump") else response
        data = dumped if isinstance(dumped, dict) else {}
        price = TRANSCRIBE_USD_PER_MINUTE.get(model)
        seconds = data.get("duration")
        if credential.provider == "openai" and price is not None and seconds:
            row.cost_usd = (price * Decimal(str(seconds)) / 60).quantize(Decimal("0.0000000001"))
        row.status = "succeeded"
    except asyncio.CancelledError:
        row.status, row.error_code = "failed", "request_cancelled"
        raise
    except Exception as error:
        raise _failed(row, error) from None
    finally:
        await client.close()
        row.latency_ms = round((monotonic() - started) * 1000)
        row.finished_at = now()
        await asyncio.shield(finish_usage(row))
    text = data.get("text") if isinstance(data.get("text"), str) else ""
    duration = data.get("duration")
    duration = float(duration) if isinstance(duration, (int, float)) else None
    language_found = data.get("language")
    return Transcript(
        text=text or "",
        language=language_found if isinstance(language_found, str) else None,
        duration=duration,
        segments=_segments(data.get("segments"), text or "", duration, data.get("words")),
    )
