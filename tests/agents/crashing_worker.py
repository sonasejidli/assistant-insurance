"""A worker for the crash test. It analyzes a claim until the legal agent asks the model, says so, and then hangs.

The test kills this process at that point, as a power cut would: nothing is acknowledged and nothing is cleaned up.

    python -m tests.agents.crashing_worker
"""

import os
import threading

from App.modules.agents.application.use_cases.run_analysis import RunAnalysis
from App.modules.agents.infrastructure.graph import checkpoints
from App.modules.agents.infrastructure.graph.workflow import LangGraphWorkflow
from App.modules.agents.infrastructure.messaging.consumer import Consumer, Route
from App.modules.agents.infrastructure.persistence.connection import open_database
from App.modules.agents.infrastructure.messaging.topology import ANALYSIS
from App.modules.agents.infrastructure.persistence.postgres_analyses import PostgresAnalyses
from tests.agents.broker import POLICY
from tests.agents.support import FakeModel, make_team


class HangingModel(FakeModel):
    def generate(self, system, content):
        if '"title": "QuestionsOutput"' in system:
            print("hanging", flush=True)
            threading.Event().wait()
        return super().generate(system, content)


def main():
    repository = PostgresAnalyses(open_database(lambda: os.environ["DATABASE_URL"], pooled=False))
    workflow = LangGraphWorkflow(make_team(HangingModel()), checkpoints.open_checkpoints)
    consumer = Consumer(lambda: os.environ["RABBITMQ_URL"], (Route(ANALYSIS, RunAnalysis(repository, workflow)),),
                        concurrency=lambda: 1, policy=lambda: POLICY, grace=lambda: 1.0)
    print("ready", flush=True)
    consumer.run()


if __name__ == "__main__":
    main()
