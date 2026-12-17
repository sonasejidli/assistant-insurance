"""Classify provider failures."""

import logging

from httpx import TimeoutException
from httpx2 import TimeoutException as SDKTimeoutException
from openrouter.errors import TooManyRequestsResponseError

from App.modules.rag.application.capture import record
from App.modules.rag.application.tracing import event
from App.modules.rag.domain.answers.recovery import DeliveryFailure
from App.modules.rag.infrastructure.config.settings import API_KEY, LLM_MODEL
from App.modules.rag.infrastructure.llm.provider_calls import provider_error


log = logging.getLogger(__name__)


def provider_failure(exc: Exception, stage: str, *, fallback: DeliveryFailure = "internal_error",
                     model: str = LLM_MODEL, api_key: str = API_KEY, provider: str = "openrouter") -> DeliveryFailure:
    details = provider_error(exc, api_key)
    http_status = details.get("http_status")
    if isinstance(exc, TooManyRequestsResponseError) or http_status == 429:
        status = "provider_rate_limit"
    elif isinstance(exc, (TimeoutException, SDKTimeoutException, TimeoutError)) or http_status in {408, 504}:
        status = "provider_timeout"
    elif http_status is not None and 500 <= http_status < 600:
        status = "provider_unavailable"
    else:
        status = fallback
    record(answer_failure={"stage": stage, "model": model, "provider": provider, **details})
    event("answer_failure", failure_stage=stage, delivery_status=status, model=model, provider=provider,
          **{key: value for key, value in details.items() if key != "provider_message"})
    log.warning("Answer withheld at %s via %s (%s, HTTP %s)", stage, provider, type(exc).__name__, http_status)
    return status
