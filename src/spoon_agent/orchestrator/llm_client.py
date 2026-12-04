"""LLM client for the planner, built on nano-harness' model factory."""

from __future__ import annotations

from typing import Any

from spoon_agent.config.profiles import ModelEndpoint


class HarnessLLMClient:
    """`LLMClient` implementation: one prompt in, plain text out.

    nano-harness owns provider and model construction, so spoon-agent does not
    re-implement an OpenAI-compatible client. The model is built on first use
    and reused; pass `model` to inject a fake in tests.
    """

    def __init__(self, endpoint: ModelEndpoint, *, model: Any | None = None) -> None:
        self._endpoint = endpoint
        self._model = model

    @property
    def model(self) -> Any:
        if self._model is None:
            from nano_harness import ModelConfig, ProviderConfig
            from nano_harness.llm.factory import build_chat_model

            provider = ProviderConfig(
                id=self._endpoint.provider_id,
                base_url=self._endpoint.base_url,
                api_key=self._endpoint.api_key,
            )
            self._model = build_chat_model(provider, ModelConfig(id=self._endpoint.model))
        return self._model

    async def complete(self, prompt: str) -> str:
        from nano_harness.llm.invoke_helpers import build_text_messages, stringify_content

        reply = await self.model.ainvoke(build_text_messages(prompt))
        return stringify_content(reply.content)
