"""
LLM Client — Multi-Provider Support
====================================

Clients for Anthropic Claude, OpenAI GPT, and Google Gemini,
with prompt caching, retry logic, and a factory function that
auto-detects the right provider from the model name.

Usage:
    client = create_client("claude-sonnet-4-6")
    runner.set_generator(client.generate)
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, TypeVar, cast

from experiment.prompts import GENOTYPE_SPEC

logger = logging.getLogger(__name__)
T = TypeVar("T")

# ---------------------------------------------------------------------------
# Lazy imports — each SDK is optional
# ---------------------------------------------------------------------------

try:
    import anthropic  # type: ignore[import-not-found]
except ImportError:
    anthropic = None  # type: ignore[assignment]

try:
    import openai  # type: ignore[import-not-found]
except ImportError:
    openai = None  # type: ignore[assignment]

try:
    from google import genai  # type: ignore[import-not-found]
except ImportError:
    genai = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


@dataclass
class CacheStats:
    """Track prompt caching effectiveness."""

    requests: int = 0
    cache_creation_tokens: int = 0
    cache_read_tokens: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def cache_hit_rate(self) -> float:
        total_cached = self.cache_creation_tokens + self.cache_read_tokens
        if total_cached == 0:
            return 0.0
        return self.cache_read_tokens / total_cached

    def to_dict(self) -> dict:
        return {
            "requests": self.requests,
            "cache_creation_tokens": self.cache_creation_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_hit_rate": round(self.cache_hit_rate, 3),
        }


@dataclass
class Generation:
    """One model reply: its text, how it ended, and what it used."""

    text: str
    # The provider's stop reason ("end_turn", "max_tokens", "refusal", ...).
    stop_reason: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_tokens: int = 0
    cache_read_tokens: int = 0


def _system_prompt(language: str) -> str:
    """Build the system prompt for a given target language."""
    if language == "geno":
        return (
            "You are an expert Geno programmer. "
            "Generate correct, idiomatic Geno code.\n\n"
            f"{GENOTYPE_SPEC}\n\n"
            "Return ONLY the code inside a single code block. No explanations."
        )
    return (
        f"You are an expert {language} programmer. "
        f"Generate correct, idiomatic {language} code.\n\n"
        "Return ONLY the code inside a single code block. No explanations."
    )


def _retry(
    fn: Callable[[], T],
    *,
    max_retries: int = 3,
    base_delay: float = 1.0,
) -> T:
    """Call *fn* with exponential backoff on transient errors."""
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            return fn()
        except Exception as exc:
            last_exc = exc
            # Treat rate-limit (429) and server errors (5xx) as retryable.
            status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
            retryable = (
                status in (429, 500, 502, 503, 529)
                or "rate" in str(exc).lower()
                or "overloaded" in str(exc).lower()
            )
            if not retryable or attempt == max_retries:
                raise
            delay = base_delay * (2**attempt)
            logger.warning(
                "Retryable error (attempt %d/%d), waiting %.1fs: %s",
                attempt + 1,
                max_retries,
                delay,
                exc,
            )
            time.sleep(delay)
    assert last_exc is not None
    raise last_exc


# ---------------------------------------------------------------------------
# Anthropic (Claude)
# ---------------------------------------------------------------------------


def _reply_text(response: Any) -> str:
    """The answer text of a Messages response.

    A reply can begin with ``thinking`` blocks and a declined request can
    carry no content, so text blocks are read by type and a refusal has no
    answer text.
    """
    if getattr(response, "stop_reason", None) == "refusal":
        return ""
    return "".join(
        block.text
        for block in response.content
        if getattr(block, "type", None) == "text"
    )


@dataclass
class AnthropicClient:
    """Claude client with prompt caching for Geno experiments."""

    model: str = "claude-sonnet-4-6"
    max_tokens: int = 2048
    # Accepted so every provider client takes the same settings, but never
    # sent: current Claude models and current versions of the SDK reject
    # sampling parameters.
    temperature: float = 0.0
    max_retries: int = 3
    cache_stats: CacheStats = field(default_factory=CacheStats)
    _client: Any = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if anthropic is None:
            raise ImportError("anthropic package required: pip install anthropic")
        self._client = anthropic.Anthropic()

    def generate(self, model: str, prompt: str, language: str) -> str:
        """Generate a solution. Compatible with ExperimentRunner.set_generator()."""
        return self.generate_detailed(model, prompt, language).text

    def generate_detailed(self, model: str, prompt: str, language: str) -> Generation:
        """Generate a solution, with how the reply ended and what it used."""
        system_blocks = self._build_system(language)

        def _call() -> Any:
            return self._client.messages.create(
                model=model,
                max_tokens=self.max_tokens,
                system=system_blocks,
                messages=[{"role": "user", "content": prompt}],
            )

        response = _retry(_call, max_retries=self.max_retries)

        usage = response.usage
        cache_creation = getattr(usage, "cache_creation_input_tokens", None) or 0
        cache_read = getattr(usage, "cache_read_input_tokens", None) or 0
        self.cache_stats.requests += 1
        self.cache_stats.input_tokens += usage.input_tokens
        self.cache_stats.output_tokens += usage.output_tokens
        self.cache_stats.cache_creation_tokens += cache_creation
        self.cache_stats.cache_read_tokens += cache_read

        return Generation(
            text=_reply_text(response),
            stop_reason=getattr(response, "stop_reason", None) or "",
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_creation_tokens=cache_creation,
            cache_read_tokens=cache_read,
        )

    def _build_system(self, language: str) -> list[dict]:
        """Build system prompt with caching for the Geno spec."""
        blocks = []
        if language == "geno":
            blocks.append(
                {
                    "type": "text",
                    "text": (
                        "You are an expert Geno programmer. "
                        "Generate correct, idiomatic Geno code.\n\n"
                        f"{GENOTYPE_SPEC}"
                    ),
                    "cache_control": {"type": "ephemeral"},
                }
            )
        else:
            blocks.append(
                {
                    "type": "text",
                    "text": (
                        f"You are an expert {language} programmer. "
                        f"Generate correct, idiomatic {language} code."
                    ),
                }
            )
        blocks.append(
            {
                "type": "text",
                "text": "Return ONLY the code inside a single code block. No explanations.",
            }
        )
        return blocks


# ---------------------------------------------------------------------------
# OpenAI (GPT-5.x, etc.)
# ---------------------------------------------------------------------------

# OpenAI reasoning-class models only accept the default temperature; an
# explicit value is rejected.
_OPENAI_FIXED_TEMPERATURE_PREFIXES = ("gpt-5", "o1", "o3", "o4")


@dataclass
class OpenAIClient:
    """OpenAI client for GPT models."""

    model: str = "gpt-5.4"
    max_tokens: int = 2048
    temperature: float = 0.0
    max_retries: int = 3
    cache_stats: CacheStats = field(default_factory=CacheStats)
    _client: Any = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if openai is None:
            raise ImportError("openai package required: pip install openai")
        self._client = openai.OpenAI()

    def generate(self, model: str, prompt: str, language: str) -> str:
        """Generate a solution. Compatible with ExperimentRunner.set_generator()."""
        return self.generate_detailed(model, prompt, language).text

    def generate_detailed(self, model: str, prompt: str, language: str) -> Generation:
        """Generate a solution, with how the reply ended and what it used."""
        system = _system_prompt(language)

        def _call() -> Any:
            kwargs: dict[str, Any] = {
                "model": model,
                # `max_tokens` is rejected by GPT-5-class and o-series models;
                # `max_completion_tokens` is the supported equivalent.
                "max_completion_tokens": self.max_tokens,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
            }
            if not model.startswith(_OPENAI_FIXED_TEMPERATURE_PREFIXES):
                kwargs["temperature"] = self.temperature
            return self._client.chat.completions.create(**kwargs)

        response = _retry(_call, max_retries=self.max_retries)

        usage = response.usage
        input_tokens = (usage.prompt_tokens or 0) if usage else 0
        output_tokens = (usage.completion_tokens or 0) if usage else 0
        self.cache_stats.requests += 1
        self.cache_stats.input_tokens += input_tokens
        self.cache_stats.output_tokens += output_tokens

        choice = response.choices[0]
        finish_reason = getattr(choice, "finish_reason", None) or ""
        # A refusal can arrive with finish_reason="stop" and no content.
        if getattr(choice.message, "refusal", None):
            finish_reason = "refusal"
        return Generation(
            text=cast(str, choice.message.content or ""),
            stop_reason=str(finish_reason),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )


# ---------------------------------------------------------------------------
# Google Gemini
# ---------------------------------------------------------------------------


def _gemini_reason_name(reason: Any) -> str:
    """Accept both SDK enums and strings."""
    if reason is None:
        return ""
    name = getattr(reason, "name", None)
    if isinstance(name, str) and name:
        return name
    value = getattr(reason, "value", None)
    if isinstance(value, str) and value:
        return value
    return str(reason)


def _gemini_stop_reason(response: Any) -> str:
    candidates = getattr(response, "candidates", None)
    if candidates:
        return _gemini_reason_name(getattr(candidates[0], "finish_reason", None))

    # Blocked prompts have no candidate. Keep the cause distinct from a
    # candidate finish reason such as OTHER, which need not be a refusal.
    feedback = getattr(response, "prompt_feedback", None)
    block = _gemini_reason_name(getattr(feedback, "block_reason", None))
    if not block or block == "BLOCK_REASON_UNSPECIFIED":
        return ""
    return f"prompt_block:{block}"


@dataclass
class GeminiClient:
    """Google Gemini client using the ``google-genai`` SDK."""

    model: str = "gemini-3.1-pro-preview"
    max_tokens: int = 2048
    temperature: float = 0.0
    max_retries: int = 3
    cache_stats: CacheStats = field(default_factory=CacheStats)
    _client: Any = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if genai is None:
            raise ImportError("google-genai package required: pip install google-genai")
        # genai.Client() reads GEMINI_API_KEY or GOOGLE_API_KEY from env by default.
        self._client = genai.Client()

    def generate(self, model: str, prompt: str, language: str) -> str:
        """Generate a solution. Compatible with ExperimentRunner.set_generator()."""
        return self.generate_detailed(model, prompt, language).text

    def generate_detailed(self, model: str, prompt: str, language: str) -> Generation:
        """Generate a solution, with how the reply ended and what it used."""
        system = _system_prompt(language)

        def _call() -> Any:
            config: dict[str, Any] = {
                "system_instruction": system,
                "max_output_tokens": self.max_tokens,
                "temperature": self.temperature,
            }
            return self._client.models.generate_content(
                model=model,
                contents=prompt,
                config=config,
            )

        response = _retry(_call, max_retries=self.max_retries)

        meta = getattr(response, "usage_metadata", None)
        input_tokens = (getattr(meta, "prompt_token_count", None) or 0) if meta else 0
        output_tokens = (
            (getattr(meta, "candidates_token_count", None) or 0) if meta else 0
        )
        self.cache_stats.requests += 1
        self.cache_stats.input_tokens += input_tokens
        self.cache_stats.output_tokens += output_tokens

        return Generation(
            text=cast(str, getattr(response, "text", None) or ""),
            stop_reason=_gemini_stop_reason(response),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

LLMClientType = AnthropicClient | OpenAIClient | GeminiClient
LLMClientClass = type[AnthropicClient] | type[OpenAIClient] | type[GeminiClient]

# Maps model-name prefixes to provider constructors
_PROVIDER_PREFIXES: list[tuple[str, LLMClientClass]] = [
    ("claude-", AnthropicClient),
    ("gpt-", OpenAIClient),
    ("o1", OpenAIClient),
    ("o3", OpenAIClient),
    ("o4", OpenAIClient),
    ("gemini-", GeminiClient),
]


def create_client(
    model: str,
    *,
    max_tokens: int = 2048,
    temperature: float = 0.0,
    max_retries: int = 3,
) -> LLMClientType:
    """Create the right LLM client for a model name.

    Raises ValueError if the model name doesn't match any known provider.
    """
    for prefix, cls in _PROVIDER_PREFIXES:
        if model.startswith(prefix):
            return cast(
                LLMClientType,
                cls(
                    model=model,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    max_retries=max_retries,
                ),
            )
    raise ValueError(
        f"Unknown model provider for {model!r}. "
        f"Expected a name starting with: "
        f"{', '.join(p for p, _ in _PROVIDER_PREFIXES)}"
    )


# Keep backward-compatible alias
LLMClient = AnthropicClient
