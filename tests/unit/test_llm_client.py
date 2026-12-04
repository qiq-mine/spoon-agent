"""Unit tests: model endpoint configuration and the planner's LLM client."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from spoon_agent.config import ModelEndpoint, Settings, load_env_file
from spoon_agent.orchestrator.llm_client import HarnessLLMClient

MODEL_ENV = ("BASE_URL", "API_KEY", "MODEL_ID")


@pytest.fixture(autouse=True)
def _clean_model_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in MODEL_ENV:
        monkeypatch.delenv(name, raising=False)


def test_endpoint_requires_all_three_values() -> None:
    assert Settings().endpoint() is None
    assert Settings(model_base_url="https://x", model_api_key="k").endpoint() is None

    settings = Settings(model_base_url="https://x/v1", model_api_key="k", model_id="m1")
    assert settings.endpoint() == ModelEndpoint(
        base_url="https://x/v1", api_key="k", model="m1", provider_id="spoon"
    )
    assert settings.endpoint().model_ref == "spoon/m1"


def test_load_env_file_does_not_override_real_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "BASE_URL=https://from-file/v1\nexport API_KEY='file-key'\nMODEL_ID=file-model\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("MODEL_ID", "real-model")

    load_env_file(env_file)
    settings = Settings.from_env()

    assert settings.model_base_url == "https://from-file/v1"
    assert settings.model_api_key == "file-key"
    assert settings.model_id == "real-model"


def test_load_env_file_tolerates_missing_file(tmp_path: Path) -> None:
    load_env_file(tmp_path / "nope.env")
    load_env_file(None)
    assert Settings.from_env().endpoint() is None


class FakeModel:
    def __init__(self, content: Any) -> None:
        self._content = content
        self.prompts: list[Any] = []

    async def ainvoke(self, messages: Any) -> Any:
        self.prompts.append(messages)
        return SimpleNamespace(content=self._content)


async def test_complete_returns_plain_text_from_block_content() -> None:
    model = FakeModel([
        {"type": "text", "text": '{"steps": []}'},
        {"type": "reasoning", "text": "x"},
    ])
    client = HarnessLLMClient(
        ModelEndpoint(base_url="https://x/v1", api_key="k", model="m1"), model=model
    )

    assert await client.complete("plan this") == '{"steps": []}'
    assert model.prompts[0][-1].content == "plan this"


async def test_complete_handles_string_content() -> None:
    model = FakeModel("  plain answer  ")
    client = HarnessLLMClient(
        ModelEndpoint(base_url="https://x/v1", api_key="k", model="m1"), model=model
    )
    assert await client.complete("hi") == "plain answer"


def test_chat_model_constructs_against_the_pinned_openai() -> None:
    """Regression: with openai 3.x this raised TypeError before any request."""
    pytest.importorskip("langchain_openai")
    client = HarnessLLMClient(
        ModelEndpoint(base_url="https://llm.test/v1", api_key="k", model="m1")
    )
    assert client.model.model_name == "m1"


def test_model_is_built_from_the_endpoint_once(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = pytest.importorskip("nano_harness.llm.factory")
    built: list[tuple[Any, Any]] = []
    sentinel = FakeModel("x")

    def fake_build(provider: Any, model: Any) -> Any:
        built.append((provider, model))
        return sentinel

    monkeypatch.setattr(factory, "build_chat_model", fake_build)
    client = HarnessLLMClient(
        ModelEndpoint(base_url="https://x/v1", api_key="k", model="m1", provider_id="spoon")
    )

    assert client.model is sentinel
    assert client.model is sentinel
    provider, model = built[0]
    assert len(built) == 1
    assert (provider.id, provider.base_url, provider.api_key) == ("spoon", "https://x/v1", "k")
    assert model.id == "m1"
