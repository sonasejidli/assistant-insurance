"""The outside services of the agents, each behind its own circuit breaker."""

from typing import Any

from App.modules.agents.application.ports import AgentModel, LegalSearch, ModelReply, ToolGateway
from App.modules.agents.domain.legal import Passage
from App.modules.agents.domain.state import AgentName
from App.modules.agents.infrastructure import settings
from App.modules.agents.infrastructure.resilience.breaker import CircuitBreaker


def breaker(service: str) -> CircuitBreaker:
    return CircuitBreaker(service, settings.breaker_failures, settings.breaker_cooldown_seconds)


class GuardedModel:
    def __init__(self, model: AgentModel, circuit: CircuitBreaker):
        self.model = model
        self.circuit = circuit

    def generate(self, system: str, content: str) -> ModelReply:
        return self.circuit.call(self.model.generate, system, content)


class GuardedSearch:
    def __init__(self, search: LegalSearch, circuit: CircuitBreaker):
        self.search = search
        self.circuit = circuit

    def find(self, question: str, limit: int) -> list[Passage]:
        return self.circuit.call(self.search.find, question, limit)


class GuardedTools:
    def __init__(self, tools: ToolGateway, circuit: CircuitBreaker):
        self.tools = tools
        self.circuit = circuit

    def call(self, agent: AgentName, tool: str, arguments: dict[str, Any]) -> dict[str, Any] | None:
        return self.circuit.call(self.tools.call, agent, tool, arguments)


class Services:
    """The services every analysis needs. A claim without a contract number never calls a tool, so tools do not count."""

    def __init__(self, *circuits: CircuitBreaker):
        self.circuits = circuits

    def retry_after(self) -> float:
        waits = [circuit.retry_after() for circuit in self.circuits]
        return max(waits) if waits else 0
