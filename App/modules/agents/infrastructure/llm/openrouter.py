"""OpenRouter implementation of the agent model port."""

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openrouter import ChatOpenRouter
from openrouter import OpenRouter
from pydantic import SecretStr

from App.modules.agents.application.ports import ModelReply
from App.modules.agents.infrastructure import settings


class OpenRouterAgentModel:
    def generate(self, system: str, content: str) -> ModelReply:
        key = settings.api_key()
        # With retries unset the SDK applies its own connection backoff.
        client = OpenRouter(api_key=key, timeout_ms=settings.model_timeout_ms(), retry_config=None)
        # Hidden reasoning counts toward max_tokens and can leave no room for the answer.
        model = ChatOpenRouter(model=settings.model(), api_key=SecretStr(key), temperature=0, client=client,
                               max_tokens=settings.max_output_tokens(), reasoning={"effort": "low"})
        response = model.invoke([SystemMessage(content=system), HumanMessage(content=content)])
        usage = response.usage_metadata
        return ModelReply(response.text, usage["input_tokens"] if usage else 0, usage["output_tokens"] if usage else 0)
