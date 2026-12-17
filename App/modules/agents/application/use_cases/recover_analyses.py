"""Continue the work that a stopped application left behind."""

from functools import partial

from App.modules.agents.application.ports import AnalysisRepository, Background
from App.modules.agents.application.use_cases.analyze_claim import AnalyzeClaim
from App.modules.agents.application.use_cases.approve_decision import ApproveDecision


class RecoverAnalyses:
    def __init__(self, repository: AnalysisRepository, background: Background, analyze: AnalyzeClaim, approve: ApproveDecision):
        self.repository = repository
        self.background = background
        self.analyze = analyze
        self.approve = approve

    def __call__(self) -> None:
        for analysis_id, status in self.repository.unfinished():
            self.background(partial(self.analyze.run if status == "running" else self.approve.finish, analysis_id))
