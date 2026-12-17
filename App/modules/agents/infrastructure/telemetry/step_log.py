"""One log line per agent step. A step holds counts, sizes and error types, never text of the claim."""

from dataclasses import asdict
import json
import logging

from App.modules.agents.domain.state import Step


log = logging.getLogger(__name__)


def log_step(analysis_id: str, step: Step) -> None:
    log.info("agent_step %s", json.dumps({"analysis_id": analysis_id, **asdict(step)}))
