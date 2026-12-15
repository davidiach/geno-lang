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


def _openai_response(text: str = "ok", finish_reason: str = "stop") -> SimpleNamespace:
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=text),
                finish_reason=finish_reason,
            )
        ],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
    )


def _gemini_response(
    text: str = "ok", finish_reason: object = "STOP"
) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        candidates=[SimpleNamespace(finish_reason=finish_reason)],
        usage_metadata=SimpleNamespace(
            prompt_token_count=12,
            candidates_token_count=7,
        ),
    )


class _RecordingEndpoint:
    """Record keyword arguments passed to an SDK create() call."""

    def __init__(self, response: SimpleNamespace) -> None:
        self.response = response
        self.calls: list[dict] = []

    def create(self, **kwargs: object) -> SimpleNamespace:
        self.calls.append(kwargs)
        return self.response


class _RecordingGeminiModels:
    """Record keyword arguments passed to google-genai models.generate_content()."""

    def __init__(self, response: SimpleNamespace) -> None:
        self.response = response
        self.calls: list[dict] = []

    def generate_content(self, **kwargs: object) -> SimpleNamespace:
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


def _install_fake_genai(
    monkeypatch: pytest.MonkeyPatch, response: SimpleNamespace | None = None
) -> _RecordingGeminiModels:
    endpoint = _RecordingGeminiModels(response or _gemini_response())
    client = SimpleNamespace(models=endpoint)
    module = SimpleNamespace(Client=lambda: client)
    monkeypatch.setattr(llm_client, "genai", module)
    return endpoint


class TestCreateClient:
    def test_routes_models_to_providers(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _install_fake_anthropic(monkeypatch, _anthropic_response())
        _install_fake_openai(monkeypatch, _openai_response())
        _install_fake_genai(monkeypatch)

        assert isinstance(create_client("claude-sonnet-4-6"), AnthropicClient)
        assert isinstance(create_client("gpt-5.4"), OpenAIClient)
        assert isinstance(create_client("o3-mini"), OpenAIClient)
        assert isinstance(create_client("o4-mini"), OpenAIClient)
        assert isinstance(create_client("gemini-3.1-pro-preview"), GeminiClient)

    def test_unknown_model_raises(self) -> None:
        with pytest.raises(ValueError, match="Unknown model provider"):
            create_client("llama-3")

    def test_missing_sdk_raises_import_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(llm_client, "anthropic", None)
        with pytest.raises(ImportError, match="anthropic package required"):
            create_client("claude-sonnet-4-6")

        monkeypatch.setattr(llm_client, "genai", None)
        with pytest.raises(ImportError, match="google-genai package required"):
            create_client("gemini-3.1-pro-preview")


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

    @pytest.mark.parametrize(
        "model", ["gpt-5.4", "gpt-5.5", "o1-preview", "o3-mini", "o4-mini"]
    )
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

    def test_detailed_reply_reports_finish_reason_and_tokens(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install_fake_openai(
            monkeypatch, _openai_response(text="def f():", finish_reason="length")
        )
        client = OpenAIClient()

        generation = client.generate_detailed("gpt-5.4", "prompt", "python")

        assert generation == Generation(
            text="def f():",
            stop_reason="length",
            input_tokens=10,
            output_tokens=5,
        )


class TestGeminiRequestParams:
    def test_uses_google_genai_models_generate_content(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        endpoint = _install_fake_genai(monkeypatch, _gemini_response("ok"))
        client = GeminiClient()

        assert client.generate(client.model, "prompt", "geno") == "ok"

        (call,) = endpoint.calls
        assert call["model"] == "gemini-3.1-pro-preview"
        assert call["contents"] == "prompt"
        assert call["config"]["max_output_tokens"] == 2048
        assert call["config"]["temperature"] == 0.0
        assert "Geno" in call["config"]["system_instruction"]

    def test_detailed_reply_extracts_enum_finish_reason_and_tokens(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        enum_reason = SimpleNamespace(name="MAX_TOKENS")
        _install_fake_genai(
            monkeypatch,
            _gemini_response(text="func f(", finish_reason=enum_reason),
        )
        client = GeminiClient()

        generation = client.generate_detailed(client.model, "prompt", "geno")

        assert generation == Generation(
            text="func f(",
            stop_reason="MAX_TOKENS",
            input_tokens=12,
            output_tokens=7,
        )
        assert client.cache_stats.input_tokens == 12
        assert client.cache_stats.output_tokens == 7
        assert client.cache_stats.requests == 1


class TestProviderOutcomeClassification:
    @pytest.mark.parametrize(
        ("provider", "block", "expected"),
        [
            ("openai", "refused by model", "refused"),
            ("openai", None, "empty"),
            ("gemini", SimpleNamespace(name="SAFETY"), "refused"),
            ("gemini", "OTHER", "refused"),
            ("gemini", "BLOCK_REASON_UNSPECIFIED", "empty"),
            ("gemini", None, "empty"),
        ],
    )
    def test_empty_reply_uses_provider_refusal_signals(
        self,
        monkeypatch: pytest.MonkeyPatch,
        provider: str,
        block: object,
        expected: str,
    ) -> None:
        from experiment.runner import (
            ExperimentConfig,
            ExperimentRunner,
            GenerationResult,
        )

        client: OpenAIClient | GeminiClient
        if provider == "openai":
            response = _openai_response(finish_reason="stop")
            response.choices[0].message = SimpleNamespace(content=None, refusal=block)
            _install_fake_openai(monkeypatch, response)
            client = OpenAIClient()
        else:
            response = _gemini_response()
            response.text = None
            response.candidates = []
            response.prompt_feedback = (
                SimpleNamespace(block_reason=block) if block else None
            )
            _install_fake_genai(monkeypatch, response)
            client = GeminiClient()

        runner = ExperimentRunner(
            ExperimentConfig(experiment_id="test", models=[client.model], problems=[])
        )
        runner.set_generator(client.generate_detailed)
        result = GenerationResult(
            model=client.model,
            problem_id="PROB-001",
            language="geno",
            trial=1,
            prompt="p",
            raw_response="",
            extracted_code="",
            generation_time_ms=0.0,
        )
        runner._generate_into(result, client.model, "p", "geno")
        assert result.outcome == expected
        assert result.input_tokens > 0

    @pytest.mark.parametrize(
        ("stop_reason", "expected"),
        [
            ("refusal", "refused"),
            ("content_filter", "refused"),
            ("SAFETY", "refused"),
            ("PROHIBITED_CONTENT", "refused"),
            ("max_tokens", "truncated"),
            ("length", "truncated"),
            ("MAX_TOKENS", "truncated"),
            ("stop", "ok"),
            ("STOP", "ok"),
        ],
    )
    def test_generation_outcome_maps_provider_stop_reasons(
        self, stop_reason: str, expected: str
    ) -> None:
        from experiment.runner import GenerationResult, _generation_outcome

        gen = GenerationResult(
            model="test",
            problem_id="PROB-001",
            language="geno",
            trial=1,
            prompt="p",
            raw_response="code",
            extracted_code="func f() -> Int\nend func",
            generation_time_ms=1.0,
            stop_reason=stop_reason,
        )
        assert _generation_outcome(gen) == expected
