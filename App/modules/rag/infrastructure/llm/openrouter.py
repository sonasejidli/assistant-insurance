"""OpenRouter implementation of the language model port."""

from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openrouter import ChatOpenRouter
from openrouter import OpenRouter
from pydantic import SecretStr

from App.modules.rag.application.ports import Chat, ModelProfile, ModelReply
from App.modules.rag.infrastructure.config.settings import API_KEY, LLM_EXPANSION_TIMEOUT_MS, LLM_MODEL, LLM_STRUCTURED_TIMEOUT_MS
from App.modules.rag.infrastructure.llm.provider_calls import invoke_provider, provider_options
from App.modules.rag.infrastructure.telemetry.langchain import model_usage, tracing_config
from App.shared.infrastructure import telemetry


# These calls fail fast. With retries unset the SDK applies its own connection backoff.
TIMEOUTS_MS = {"structured": LLM_STRUCTURED_TIMEOUT_MS, "query_expansion": LLM_EXPANSION_TIMEOUT_MS}


class OpenRouterModel:
    @property
    def name(self) -> str:
        return LLM_MODEL

    def configured(self) -> bool:
        return bool(API_KEY and LLM_MODEL)

    def chat(self, profile: ModelProfile, *, max_tokens: int) -> Chat:
        options: dict[str, Any] = {}
        if profile == "answer":
            # Hidden reasoning counts toward max_tokens and can leave no room for the answer.
            options = {"reasoning": {"effort": "low"}, **provider_options(API_KEY)}
        elif timeout := TIMEOUTS_MS.get(profile):
            client = provider_options(API_KEY).get("client")
            if client is None:
                client = OpenRouter(api_key=API_KEY, timeout_ms=timeout, retry_config=None)
            options = {"client": client}
        model = ChatOpenRouter(model=LLM_MODEL, api_key=SecretStr(API_KEY), temperature=0, max_tokens=max_tokens, **options)

        def invoke(system, content, *, purpose, attempt=None):
            with telemetry.model_call("rag", "openrouter", LLM_MODEL):
                if system is None:
                    response = model.invoke(content, config=tracing_config())
                else:
                    messages = [SystemMessage(content=system), HumanMessage(content=content)]
                    response = invoke_provider(model.invoke, messages, config=tracing_config(), purpose=purpose, attempt=attempt)
            return ModelReply(response.text, getattr(response, "response_metadata", None) or {}, model_usage(response))

        return invoke
