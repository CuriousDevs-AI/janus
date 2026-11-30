from datetime import datetime
from decimal import Decimal
from typing import Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    SecretStr,
    field_validator,
    model_validator,
)

Provider = Literal[
    "openai",
    "anthropic",
    "gemini",
    "openai_compatible",
    # Providers with a free API key and a fixed endpoint (ai.catalog).
    "openrouter",
    "groq",
    "cerebras",
    "mistral",
    "sambanova",
    "github",
    "nvidia",
    "huggingface",
]
LOCAL_HOSTS = ("localhost", "127.0.0.1", "host.docker.internal")


class CredentialPut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(min_length=1, max_length=160, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$")
    apiKey: SecretStr | None = Field(default=None, min_length=8, max_length=4096)
    baseUrl: HttpUrl | None = None
    enabled: bool = True

    @field_validator("apiKey")
    @classmethod
    def valid_key(cls, key: SecretStr | None) -> SecretStr | None:
        if key and any(ord(c) < 33 or ord(c) > 126 for c in key.get_secret_value()):
            raise ValueError("API keys must contain only visible ASCII characters")
        return key

    @model_validator(mode="after")
    def valid_url(self) -> Self:
        url = self.baseUrl
        # Plain HTTP only for a model server on this machine, such as Ollama; the operator must
        # still list the address in JANUS_AI_ALLOWED_BASE_URLS.
        local = url is not None and url.scheme == "http" and url.host in LOCAL_HOSTS
        if url and (
            (url.scheme != "https" and not local)
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            raise ValueError("Use an HTTPS API base URL without credentials, query or fragment")
        return self


class CredentialOut(BaseModel):
    id: str
    provider: Provider
    model: str
    keyLastFour: str
    baseUrl: str | None
    enabled: bool
    createdAt: datetime
    updatedAt: datetime


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1, max_length=32000)


class UsageOut(BaseModel):
    id: str
    tenantId: str
    date: datetime
    provider: str
    model: str
    category: Literal["llm"] = "llm"
    feature: str
    status: Literal["pending", "succeeded", "failed"]
    inputTokens: int | None
    outputTokens: int | None
    units: int | None
    costUsd: Decimal | None
    costEstimated: bool
    errorCode: str | None
    errorDetail: str | None = None
    # What the call was for, in words ("Workflow AI: classify"), as on the usage page's lines.
    featureLabel: str | None = None
    latencyMs: int | None
    finishedAt: datetime | None


class CompletionOut(BaseModel):
    text: str
    usage: UsageOut


class SetupIn(BaseModel):
    """Guided setup: a key (or the saved one), and a model if the person chose one; otherwise
    Janus lists the provider's models and picks the first that answers."""

    model_config = ConfigDict(extra="forbid")
    apiKey: SecretStr | None = Field(default=None, min_length=8, max_length=4096)
    model: str | None = Field(
        default=None, min_length=1, max_length=160, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$"
    )
    # Models not to pick, such as the one just retired.
    avoid: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("apiKey")
    @classmethod
    def valid_key(cls, key: SecretStr | None) -> SecretStr | None:
        return CredentialPut.valid_key(key)


class ModelInfo(BaseModel):
    id: str
    # Answers with tools (Janus Intelligence's actions); None when the provider does not say.
    tools: bool | None = None


class Tried(BaseModel):
    model: str
    error: str


class SetupOut(BaseModel):
    credential: CredentialOut
    model: str
    # Where the list came from: the provider itself for this key, or Janus's built-in list.
    listedBy: Literal["provider", "catalog"]
    models: list[ModelInfo]
    tried: list[Tried]
    tools: bool | None
    limits: str | None
    limitsUrl: str | None
    # The free limits are tight for this model; `lighter` is the faster model to suggest.
    tight: bool
    lighter: str | None
    hint: str | None
    # The provider also gives embeddings, so knowledge search understands meaning.
    embeddings: bool


class Problem(BaseModel):
    code: Literal["model_retired"]
    provider: Provider
    model: str
    message: str


class StatusOut(BaseModel):
    """Whether AI is on for this company, for every AI surface's "Turn on AI" card."""

    on: bool
    provider: Provider | None
    model: str | None
    canManage: bool
    problem: Problem | None
    semantic: bool
