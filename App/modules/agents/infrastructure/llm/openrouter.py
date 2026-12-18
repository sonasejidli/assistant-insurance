"""OpenRouter implementation of the agent model port."""

import httpx
import httpx2
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openrouter import ChatOpenRouter
from openrouter import OpenRouter
from openrouter.errors import NoResponseError
from pydantic import SecretStr

from App.modules.agents.application.ports import ModelReply, Unavailable
from App.modules.agents.infrastructure import settings
from App.shared.infrastructure import telemetry


def temporary(exc: Exception) -> bool:
    """Tell whether a later call may succeed: no answer, too many requests, or a failure on the side of the provider.

    A refused key, an empty balance or a refused request stays the same, however often it is repeated.
    """
    if isinstance(exc, (httpx.TransportError, httpx2.TransportError, NoResponseError, TimeoutError, ConnectionError)):
        return True
    status = getattr(exc, "status_code", None)
    return type(status) is int and (status in {408, 429} or status >= 500)


class OpenRouterAgentModel:
    def generate(self, system: str, content: str) -> ModelReply:
        key = settings.api_key()
        # With retries unset the SDK applies its own connection backoff.
        client = OpenRouter(api_key=key, server_url=settings.model_url(), timeout_ms=settings.model_timeout_ms(),
                            retry_config=None)
        # Hidden reasoning counts toward max_tokens and can leave no room for the answer.
        model = ChatOpenRouter(model=settings.model(), api_key=SecretStr(key), temperature=0, client=client,
                               max_tokens=settings.max_output_tokens(), reasoning={"effort": "low"})
        with telemetry.model_call("agents", "openrouter", settings.model()) as call:
            try:
                response = model.invoke([SystemMessage(content=system), HumanMessage(content=content)])
            except Exception as exc:
                if temporary(exc):
                    # The text of the error may quote the request, so only its type is passed on.
                    raise Unavailable(f"model:{type(exc).__name__}") from None
                raise
            usage = response.usage_metadata
            reply = ModelReply(response.text, usage["input_tokens"] if usage else 0, usage["output_tokens"] if usage else 0)
            call.set_attributes({"gen_ai.usage.input_tokens": reply.input_tokens, "gen_ai.usage.output_tokens": reply.output_tokens})
        return reply
