"""Providers that give a free API key, with their official endpoints and their free models.

Each is a built-in provider with a fixed official HTTPS endpoint, as OpenAI and Anthropic are, so a
company can keep a key for every one and the operator lists nothing. Gemini has its own adapter;
the rest speak the OpenAI chat format. Model names change as providers retire them (Groq shut its
Llama models down on 16 Aug 2026; Mistral retired open-mistral-nemo on 31 Jul 2026; Cerebras now
serves gpt-oss-120b and qwen-3.8-27b only), so guided setup lists the models the provider offers
the key right now (ai.service.provider_models) and falls back to `models` here, in the same
preferred order. Limits are the providers' own published numbers, checked on 30 Nov 2026; each
account's live limits are on the provider's own page.

Checked against (30 Nov 2026):
- Groq: console.groq.com/docs/models, /docs/rate-limits, /docs/tool-use, /docs/deprecations and
  /docs/api-reference (no embeddings endpoint)
- Gemini: aistudio.google.com/docs/models, /docs/embeddings, /docs/rate-limits
- OpenRouter: openrouter.ai/docs/api-reference/limits, /docs/api-reference/embeddings
- Cerebras: inference-docs.cerebras.ai/models/overview, /support/rate-limits
- Mistral: docs.mistral.ai/models/, /models/mistral-embed-23-12
- OpenAI: developers.openai.com/api/docs/guides/embeddings
SambaNova, GitHub Models, NVIDIA and Hugging Face were not re-checked: their lists are examples.
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class FreeProvider:
    id: str
    name: str
    # Its own provider id; Gemini uses the built-in Gemini adapter.
    provider: str
    # The fixed endpoint, for a provider in the OpenAI format; None for Gemini's own adapter.
    base_url: str | None
    # Free models in the order Janus prefers them; the provider's live list wins (see above).
    models: tuple[str, ...]
    limits: str
    key_url: str
    models_url: str
    # Offered first in the guided "Turn on AI" setup.
    featured: bool = False
    # Models that answer with tools (Janus Intelligence's actions); ("*",) for every model.
    tools: tuple[str, ...] = ()
    # The smaller, faster model to suggest when the free limits are tight for the first one.
    lighter: str | None = None
    # Free tokens per minute per model, where the provider publishes them.
    tokens_per_minute: dict[str, int] = field(default_factory=dict)
    # Free requests per minute per model ("*": every model), where published.
    requests_per_minute: dict[str, int] = field(default_factory=dict)
    limits_url: str | None = None


@dataclass(frozen=True)
class Embedding:
    """A provider's text embedding model, for semantic knowledge search."""

    model: str
    # The vector size asked for (shorter, where the provider allows it), else the model's own.
    dimensions: int | None
    # Below this cosine similarity a passage is not a match by meaning. Each model's scale
    # differs (Gemini's and Mistral's scores run higher than OpenAI's), so it is set per model.
    min_similarity: float
    # Included in the provider's free tier.
    free: bool


# Providers with a text embedding API, from their docs. Groq has no embeddings endpoint, Cerebras
# lists no embedding model, and OpenRouter's embeddings are paid (no free embedding model), so
# those keys keep keyword search. An OpenAI-compatible server (Ollama, vLLM) needs
# JANUS_AI_COMPATIBLE_EMBEDDING_MODEL set to one of its embedding models.
EMBEDDINGS: dict[str, Embedding] = {
    "openai": Embedding("text-embedding-3-small", None, 0.3, free=False),
    "gemini": Embedding("gemini-embedding-2", 768, 0.55, free=True),
    "mistral": Embedding("mistral-embed", None, 0.7, free=True),
}
# For "semantic search needs an embedding-capable key": the providers that work, in plain words.
EMBEDDING_PROVIDERS = (
    "Google Gemini (free key)",
    "Mistral (free plan)",
    "OpenAI",
    "your own OpenAI-compatible server with an embedding model",
)

FREE: tuple[FreeProvider, ...] = (
    FreeProvider(
        id="groq",
        name="Groq",
        provider="groq",
        base_url="https://api.groq.com/openai/v1",
        models=(
            "openai/gpt-oss-120b",
            "openai/gpt-oss-20b",
            "qwen/qwen3.8-27b",
        ),
        limits=(
            "Free: 30 requests a minute, 1,000 a day and 8,000 tokens a minute (200,000 a day)"
            " for each of gpt-oss-120b, gpt-oss-20b and qwen3.8-27b. Very fast. No embeddings,"
            " so knowledge search stays keyword-based."
        ),
        key_url="https://console.groq.com/keys",
        models_url="https://console.groq.com/docs/models",
        featured=True,
        # "All models hosted on Groq support tool use" (docs/tool-use).
        tools=("*",),
        lighter="openai/gpt-oss-20b",
        tokens_per_minute={
            "openai/gpt-oss-120b": 8000,
            "openai/gpt-oss-20b": 8000,
            "qwen/qwen3.8-27b": 8000,
        },
        requests_per_minute={"*": 30},
        limits_url="https://console.groq.com/settings/limits",
    ),
    FreeProvider(
        id="gemini",
        name="Google Gemini",
        provider="gemini",
        base_url=None,
        models=(
            # Google's "-latest" name follows its current Flash model; dated names retire
            # (gemini-2.5-flash routes to gemini-3.5-flash-lite from 1 Dec 2026).
            "gemini-flash-latest",
            "gemini-3.5-flash-lite",
            "gemini-3.8-flash",
        ),
        limits=(
            "Free tier with Google's per-model limits, shown in AI Studio. Also gives free"
            " embeddings, so knowledge search understands meaning, not only words."
        ),
        key_url="https://aistudio.google.com/apikey",
        models_url="https://aistudio.google.com/docs/models",
        featured=True,
        tools=("*",),
        lighter="gemini-3.5-flash-lite",
        limits_url="https://aistudio.google.com/rate-limit",
    ),
    FreeProvider(
        id="openrouter",
        name="OpenRouter",
        provider="openrouter",
        base_url="https://openrouter.ai/api/v1",
        models=(
            "google/gemma-4-31b-it:free",
            "nvidia/nemotron-3-ultra-550b-a55b:free",
            "google/gemma-4-26b-a4b-it:free",
            "nvidia/nemotron-3.5-lightning:free",
        ),
        limits=(
            "Models ending in :free cost nothing: 20 requests a minute and 50 a day (1,000 a day"
            " once you have bought 10 credits). No free embeddings."
        ),
        key_url="https://openrouter.ai/keys",
        models_url="https://openrouter.ai/models?max_price=0",
        featured=True,
        # Varies by model; the live list says which take tools (supported_parameters).
        tools=(),
        requests_per_minute={"*": 20},
        limits_url="https://openrouter.ai/docs/api-reference/limits",
    ),
    FreeProvider(
        id="cerebras",
        name="Cerebras",
        provider="cerebras",
        base_url="https://api.cerebras.ai/v1",
        models=(
            # qwen-3.8-27b first: 300 requests a minute, against gpt-oss-120b's 5.
            "qwen-3.8-27b",
            "gpt-oss-120b",
        ),
        limits=(
            "Free trial: qwen-3.8-27b 300 requests and 150,000 tokens a minute; gpt-oss-120b"
            " 5 requests and 30,000 tokens a minute, 1 million tokens a day. No embeddings."
        ),
        key_url="https://cloud.cerebras.ai",
        models_url="https://inference-docs.cerebras.ai/models/overview",
        featured=True,
        tools=("*",),
        lighter="qwen-3.8-27b",
        tokens_per_minute={"qwen-3.8-27b": 150000, "gpt-oss-120b": 30000},
        requests_per_minute={"qwen-3.8-27b": 300, "gpt-oss-120b": 5},
        limits_url="https://inference-docs.cerebras.ai/support/rate-limits",
    ),
    FreeProvider(
        id="mistral",
        name="Mistral",
        provider="mistral",
        base_url="https://api.mistral.ai/v1",
        models=("mistral-small-latest",),
        limits="Free plan with Mistral's rate limits. Gives embeddings (mistral-embed) too.",
        key_url="https://console.mistral.ai/api-keys",
        models_url="https://docs.mistral.ai/models/",
        tools=("*",),
    ),
    FreeProvider(
        id="sambanova",
        name="SambaNova",
        provider="sambanova",
        base_url="https://api.sambanova.ai/v1",
        models=(
            "Meta-Llama-3.3-70B-Instruct",
            "Meta-Llama-3.1-8B-Instruct",
        ),
        limits="Free tier with SambaNova's rate limits.",
        key_url="https://cloud.sambanova.ai/apis",
        models_url="https://docs.sambanova.ai/cloud/docs/get-started/supported-models",
    ),
    FreeProvider(
        id="github",
        name="GitHub Models",
        provider="github",
        base_url="https://models.github.ai/inference",
        models=(
            "openai/gpt-4.1-mini",
            "meta/Llama-3.3-70B-Instruct",
        ),
        limits="Free with a GitHub token, within GitHub's rate limits.",
        key_url="https://github.com/settings/tokens",
        models_url="https://github.com/marketplace?type=models",
    ),
    FreeProvider(
        id="nvidia",
        name="NVIDIA",
        provider="nvidia",
        base_url="https://integrate.api.nvidia.com/v1",
        models=(
            "meta/llama-3.3-70b-instruct",
            "deepseek-ai/deepseek-r1",
        ),
        limits="Free credits for developers.",
        key_url="https://build.nvidia.com",
        models_url="https://build.nvidia.com/models",
    ),
    FreeProvider(
        id="huggingface",
        name="Hugging Face",
        provider="huggingface",
        base_url="https://router.huggingface.co/v1",
        models=(
            "meta-llama/Llama-3.3-70B-Instruct",
            "Qwen/Qwen2.5-72B-Instruct",
        ),
        limits="Free monthly credits.",
        key_url="https://huggingface.co/settings/tokens",
        models_url="https://huggingface.co/models?inference_provider=all",
    ),
)

# Built-in providers that speak the OpenAI chat format at a fixed endpoint.
COMPATIBLE: dict[str, str] = {item.provider: item.base_url for item in FREE if item.base_url}
PROVIDERS = ("openai", "anthropic", "gemini", "openai_compatible", *COMPATIBLE)
# Free limits below these are tight for Janus Intelligence, which sends the records behind a
# question (often 3,000 to 6,000 tokens a call) and may call the model a few times per question.
TIGHT_TOKENS_PER_MINUTE = 10000
TIGHT_REQUESTS_PER_MINUTE = 10


def free(provider: str) -> FreeProvider | None:
    return next((item for item in FREE if item.provider == provider), None)


def takes_tools(provider: str, model: str) -> bool | None:
    """Whether a free provider's model answers with tools; None when not known here."""
    item = free(provider)
    if item is None or not item.tools:
        return None
    return "*" in item.tools or model in item.tools


def free_limits(provider: str, model: str) -> tuple[int | None, int | None]:
    """A free model's published (tokens, requests) a minute; None where not published."""
    item = free(provider)
    if item is None:
        return None, None
    tokens = item.tokens_per_minute.get(model, item.tokens_per_minute.get("*"))
    requests = item.requests_per_minute.get(model, item.requests_per_minute.get("*"))
    return tokens, requests


def tight(provider: str, model: str) -> bool:
    tokens, requests = free_limits(provider, model)
    return (tokens is not None and tokens < TIGHT_TOKENS_PER_MINUTE) or (
        requests is not None and requests < TIGHT_REQUESTS_PER_MINUTE
    )
