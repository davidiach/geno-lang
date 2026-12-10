"""
Tests for multi-provider LLM client request construction.
"""

from types import SimpleNamespace

import pytest

pytest.importorskip("yaml", reason="pyyaml required for experiment tooling tests")

from experiment import llm_client
from experiment.llm_client import (
    AnthropicClient,
    GeminiClient,
    Generation,
    OpenAIClient,
    create_client,
)


def _anthropic_response(text: str = "ok") -> SimpleNamespace:
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)],
        stop_reason="end_turn",
        usage=SimpleNamespace(input_tokens=10, output_tokens=5),
    )


def _openai_response(text: str = "ok") -> SimpleNamespace:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
    )


class _RecordingEndpoint:
    """Record keyword arguments passed to an SDK create() call."""

    def __init__(self, response: SimpleNamespace) -> None:
        self.response = response
        self.calls: list[dict] = []

    def create(self, **kwargs: object) -> SimpleNamespace:
        self.calls.append(kwargs)
        return self.response


def _install_fake_anthropic(
    monkeypatch: pytest.MonkeyPatch, response: SimpleNamespace
) -> _RecordingEndpoint:
    endpoint = _RecordingEndpoint(response)
    client = SimpleNamespace(messages=endpoint)
    module = SimpleNamespace(Anthropic=lambda: client)
    monkeypatch.setattr(llm_client, "anthropic", module)
    return endpoint


def _install_fake_openai(
    monkeypatch: pytest.MonkeyPatch, response: SimpleNamespace
) -> _RecordingEndpoint:
    endpoint = _RecordingEndpoint(response)
    client = SimpleNamespace(chat=SimpleNamespace(completions=endpoint))
    module = SimpleNamespace(OpenAI=lambda: client)
    monkeypatch.setattr(llm_client, "openai", module)
    return endpoint


def _install_fake_genai(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    module = SimpleNamespace(configure=lambda **kwargs: None)
    monkeypatch.setattr(llm_client, "genai", module)
    return module


class TestCreateClient:
    def test_routes_models_to_providers(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _install_fake_anthropic(monkeypatch, _anthropic_response())
        _install_fake_openai(monkeypatch, _openai_response())
        _install_fake_genai(monkeypatch)

        assert isinstance(create_client("claude-sonnet-4-6"), AnthropicClient)
        assert isinstance(create_client("gpt-5.4"), OpenAIClient)
        assert isinstance(create_client("o3-mini"), OpenAIClient)
        assert isinstance(create_client("gemini-2.5-pro"), GeminiClient)

    def test_unknown_model_raises(self) -> None:
        with pytest.raises(ValueError, match="Unknown model provider"):
            create_client("llama-3")

    def test_missing_sdk_raises_import_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(llm_client, "anthropic", None)
        with pytest.raises(ImportError, match="anthropic package required"):
            create_client("claude-sonnet-4-6")


class TestAnthropicRequestParams:
    def test_request_carries_model_and_output_limit(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        endpoint = _install_fake_anthropic(monkeypatch, _anthropic_response())
        client = AnthropicClient()

        assert client.generate("claude-sonnet-4-6", "prompt", "python") == "ok"

        (call,) = endpoint.calls
        assert call["model"] == "claude-sonnet-4-6"
        assert call["max_tokens"] == 2048

    @pytest.mark.parametrize(
        "model",
        [
            "claude-sonnet-4-6",
            "claude-haiku-4-5",
            "claude-opus-4-8",
            "claude-opus-5-5",
            "claude-sonnet-5-5",
            "claude-haiku-5-5",
            "claude-fable-5-2",
        ],
    )
    def test_temperature_is_never_sent(
        self, monkeypatch: pytest.MonkeyPatch, model: str
    ) -> None:
        endpoint = _install_fake_anthropic(monkeypatch, _anthropic_response())
        client = create_client(model, temperature=0.7)

        client.generate(model, "prompt", "python")

        (call,) = endpoint.calls
        assert "temperature" not in call

    def test_geno_system_prompt_is_cached(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        endpoint = _install_fake_anthropic(monkeypatch, _anthropic_response())
        client = AnthropicClient()

        client.generate("claude-sonnet-4-6", "prompt", "geno")

        (call,) = endpoint.calls
        assert call["system"][0]["cache_control"] == {"type": "ephemeral"}


class TestAnthropicReply:
    def test_answer_is_read_past_leading_thinking_blocks(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        response = SimpleNamespace(
            content=[
                SimpleNamespace(type="thinking", thinking=""),
                SimpleNamespace(type="text", text="first "),
                SimpleNamespace(type="text", text="second"),
            ],
            stop_reason="end_turn",
            usage=SimpleNamespace(input_tokens=10, output_tokens=5),
        )
        _install_fake_anthropic(monkeypatch, response)
        client = AnthropicClient()

        assert client.generate("claude-opus-5-5", "prompt", "python") == "first second"

    def test_refusal_has_no_answer_text(self, monkeypatch: pytest.MonkeyPatch) -> None:
        response = SimpleNamespace(
            content=[SimpleNamespace(type="text", text="I can't help with")],
            stop_reason="refusal",
            usage=SimpleNamespace(input_tokens=10, output_tokens=0),
        )
        _install_fake_anthropic(monkeypatch, response)
        client = AnthropicClient()

        generation = client.generate_detailed("claude-fable-5-2", "prompt", "python")

        assert generation.text == ""
        assert generation.stop_reason == "refusal"

    def test_reply_with_no_content_is_empty(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        response = SimpleNamespace(
            content=[],
            stop_reason="refusal",
            usage=SimpleNamespace(input_tokens=10, output_tokens=0),
        )
        _install_fake_anthropic(monkeypatch, response)
        client = AnthropicClient()

        assert client.generate("claude-fable-5-2", "prompt", "python") == ""

    def test_detailed_reply_reports_stop_reason_and_token_counts(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        response = SimpleNamespace(
            content=[SimpleNamespace(type="text", text="def f(")],
            stop_reason="max_tokens",
            usage=SimpleNamespace(
                input_tokens=10,
                output_tokens=2048,
                cache_creation_input_tokens=None,
                cache_read_input_tokens=1500,
            ),
        )
        _install_fake_anthropic(monkeypatch, response)
        client = AnthropicClient()

        generation = client.generate_detailed("claude-sonnet-4-6", "prompt", "geno")

        assert generation == Generation(
            text="def f(",
            stop_reason="max_tokens",
            input_tokens=10,
            output_tokens=2048,
            cache_creation_tokens=0,
            cache_read_tokens=1500,
        )
        assert client.cache_stats.to_dict() == {
            "requests": 1,
            "cache_creation_tokens": 0,
            "cache_read_tokens": 1500,
            "input_tokens": 10,
            "output_tokens": 2048,
            "cache_hit_rate": 1.0,
        }


class TestOpenAIRequestParams:
    def test_uses_max_completion_tokens(self, monkeypatch: pytest.MonkeyPatch) -> None:
        endpoint = _install_fake_openai(monkeypatch, _openai_response())
        client = OpenAIClient()

        assert client.generate("gpt-5.4", "prompt", "python") == "ok"

        (call,) = endpoint.calls
        assert call["max_completion_tokens"] == 2048
        assert "max_tokens" not in call

    @pytest.mark.parametrize("model", ["gpt-5.4", "gpt-5.5", "o1-preview", "o3-mini"])
    def test_temperature_omitted_for_reasoning_models(
        self, monkeypatch: pytest.MonkeyPatch, model: str
    ) -> None:
        endpoint = _install_fake_openai(monkeypatch, _openai_response())
        client = OpenAIClient()

        client.generate(model, "prompt", "python")

        (call,) = endpoint.calls
        assert "temperature" not in call

    def test_temperature_sent_for_legacy_models(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        endpoint = _install_fake_openai(monkeypatch, _openai_response())
        client = OpenAIClient()

        client.generate("gpt-4.1", "prompt", "python")

        (call,) = endpoint.calls
        assert call["temperature"] == 0.0
