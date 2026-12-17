"""Score a saved `evaluation.rag_run` capture with DeepEval.

Run from the repository root in an environment with evaluation/requirements-deepeval.txt installed:

    python -m evaluation.evaluate_deepeval RUN_DIRECTORY --judge MODEL --output report.json

Expected answers come from the seven-case draft, which has not had expert review. Retrieval recall is not scored
here: `python -m evaluation.rag_run replay RUN_DIRECTORY` measures it from labelled passage IDs.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
from statistics import mean
import time

os.environ.setdefault("DEEPEVAL_TELEMETRY_OPT_OUT", "1")
os.environ.setdefault("DEEPEVAL_DISABLE_DOTENV", "1")

from deepeval.metrics import AnswerRelevancyMetric, FaithfulnessMetric, GEval
from deepeval.metrics.g_eval import Rubric
from deepeval.metrics.utils import trimAndLoadJson
from deepeval.models import DeepEvalBaseLLM
from deepeval.test_case import LLMTestCase, SingleTurnParams
from dotenv import dotenv_values
from openai import APIConnectionError, APIStatusError, OpenAI

HERE = Path(__file__).resolve().parent
CORRECTNESS_STEPS = [
    "The expected output lists each question with the legal facts a correct answer needs and the points the sources "
    "leave unresolved. It may be in English while the actual output is in Azerbaijani. Compare meaning, not language "
    "or wording.",
    "Check whether any statement in the actual output contradicts a fact in the expected output.",
    "Check which facts from the expected output, including their conditions and limits, the actual output leaves out.",
    "Check whether the actual output states as certain something that the expected output marks as unresolved. Leaving "
    "an unresolved point out is not an error.",
    "Do not lower the score for additional statements that contradict nothing in the expected output. Support by the "
    "sources and relevance to the question are scored by other metrics.",
]
CORRECTNESS_RUBRIC = [
    Rubric(score_range=(0, 0), expected_outcome="Gives none of the expected facts, or contradicts all of them."),
    Rubric(score_range=(1, 3), expected_outcome="Contradicts an expected fact, or leaves out most of the expected facts."),
    Rubric(score_range=(4, 6), expected_outcome="Contradicts nothing, but leaves out an important fact, condition or limit, "
                                                "or states an unresolved point as certain."),
    Rubric(score_range=(7, 8), expected_outcome="Gives every important fact, contradicts nothing and claims no false "
                                                "certainty. Only minor details are missing."),
    Rubric(score_range=(9, 10), expected_outcome="Gives every expected fact with its conditions, contradicts nothing and "
                                                 "claims no false certainty."),
]
# The lowest rubric score without an important gap or error. It must match the rubric bands above.
CORRECTNESS_THRESHOLD = 0.7


class Judge(DeepEvalBaseLLM):
    """OpenRouter judge. Replies are cached on disk so an interrupted run can resume without repeat calls."""

    def __init__(self, model, api_key, cache):
        self.client = OpenAI(base_url="https://openrouter.ai/api/v1", api_key=api_key, timeout=180, max_retries=0)
        self.cache, self.calls = cache, 0
        cache.mkdir(parents=True, exist_ok=True)
        super().__init__(model)

    def load_model(self):
        return self

    def get_model_name(self):
        return self.name

    def generate(self, prompt):
        path = self.cache / (hashlib.sha256(f"{self.name}\n{prompt}".encode("utf-8")).hexdigest() + ".txt")
        if path.exists():
            return path.read_text(encoding="utf-8")
        for attempt in range(6):
            try:
                self.calls += 1
                reply = self.client.chat.completions.create(
                    model=self.name, temperature=0, messages=[{"role": "user", "content": prompt}])
                text = reply.choices[0].message.content if reply.choices else None
                trimAndLoadJson(text)  # an unreadable reply must not be cached
                path.write_text(text, encoding="utf-8")
                return text
            except ValueError as exc:
                error = exc
            except (APIConnectionError, APIStatusError) as exc:
                status = getattr(exc, "status_code", None)
                if (status is not None and status != 429 and status < 500) or "per-day" in str(exc):
                    raise
                error = exc
            if attempt < 5:
                time.sleep(min(60, 8 * 2 ** attempt))
        raise error

    async def a_generate(self, prompt):
        return self.generate(prompt)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def expected_output(case):
    lines = []
    for part in case["parts"].values():
        lines.append(f"Question: {part['question']}\nFacts: {part['expected_answer'] or 'None in the sources.'}")
        if part["unresolved"]:
            lines.append("Unresolved: " + " ".join(part["unresolved"]))
    return "\n".join(lines)


def context(row):
    """Return the passages as the generator saw them, including law titles and article numbers."""
    attempts = row.get("generation_attempts") or []
    evidence = attempts[-1].get("evidence_context") if attempts else None
    if not evidence:
        return [item["text"] for item in row.get("assembled_evidence") or []]
    passages = re.findall(r"<source .*?</source>", evidence, re.DOTALL)
    if len(passages) != len(attempts[-1].get("sources") or []):
        raise ValueError(f"Cannot separate the captured passages for {row['case_id']}")
    return passages


def outcome(row):
    if row.get("decision_reason") == "accepted_answer":
        return "answered"
    if row.get("mode") == "NOT_FOUND":
        return "abstained"
    return row.get("decision_reason") or row.get("status") or "failed"


def metrics_for(result, judge, threshold):
    if result != "answered":
        # Without claims DeepEval scores faithfulness as 1, so replies that are not answers are left out.
        return {}
    options = {"model": judge, "async_mode": False}
    return {
        "faithfulness": FaithfulnessMetric(**options, threshold=threshold, include_reason=False, penalize_ambiguous_claims=True),
        "answer_relevancy": AnswerRelevancyMetric(**options, threshold=threshold, include_reason=False),
        "correctness": GEval(
            name="Correctness", evaluation_steps=CORRECTNESS_STEPS, rubric=CORRECTNESS_RUBRIC, **options,
            threshold=CORRECTNESS_THRESHOLD,
            # The expected output already repeats each question, so the steps do not need the input.
            evaluation_params=[SingleTurnParams.ACTUAL_OUTPUT, SingleTurnParams.EXPECTED_OUTPUT]),
    }


def details(metric):
    verdicts = getattr(metric, "verdicts", None) or []
    return {"reason": getattr(metric, "reason", None), "claims": getattr(metric, "claims", None),
            "verdicts": [verdict.model_dump(mode="json") for verdict in verdicts]}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("run", type=Path)
    parser.add_argument("--judge", required=True, help="OpenRouter model ID. Use a different model from the generator.")
    parser.add_argument("--dataset", type=Path, default=HERE / "latest_seven_dataset.json")
    parser.add_argument("--threshold", type=float, default=0.7,
                        help="Pass mark for faithfulness and answer relevancy. The correctness rubric sets its own.")
    parser.add_argument("--cache", type=Path, default=Path(".venv/deepeval-cache"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    key = os.getenv("OPENROUTER_API_KEY") or dotenv_values(HERE.parent / "App" / ".env").get("OPENROUTER_API_KEY")
    if not key:
        parser.error("OPENROUTER_API_KEY is not set")
    judge = Judge(args.judge, key, args.cache)
    rows = []
    for case in read(args.dataset)["queries"]:
        row = read(args.run / f"{case['id']}.json")["payload"]
        if row["query"] != case["query"]:
            raise ValueError(f"The capture does not match the dataset for {case['id']}")
        result, passages = outcome(row), context(row)
        test = LLMTestCase(input=case["query"], actual_output=row.get("answer") or "",
                           expected_output=expected_output(case), retrieval_context=passages)
        scores = {}
        for name, metric in metrics_for(result, judge, args.threshold).items():
            try:
                metric.measure(test, _show_indicator=False)
                scores[name] = {"score": metric.score, "passed": bool(metric.is_successful()), **details(metric)}
            except Exception as exc:
                scores[name] = {"score": None, "passed": None, "error": f"{type(exc).__name__}: {exc}"[:400]}
            print(case["id"], result, name, scores[name]["score"], scores[name].get("error", ""), flush=True)
        rows.append({"id": case["id"], "query": case["query"], "outcome": result, "mode": row.get("mode"),
                     "expected_mode": case["expected_mode"], "answer": row.get("answer"),
                     "passages": len(passages), "metrics": scores})
    summary = {}
    for name in ("faithfulness", "answer_relevancy", "correctness"):
        values = [row["metrics"][name] for row in rows if name in row["metrics"]]
        scored = [value for value in values if value["score"] is not None]
        summary[name] = {"scored": len(scored), "errors": len(values) - len(scored),
                         "passed": sum(value["passed"] for value in scored),
                         "mean": mean(value["score"] for value in scored) if scored else None}
    report = {"draft_only": True, "judge": args.judge, "threshold": args.threshold, "correctness_threshold": CORRECTNESS_THRESHOLD,
              "generator": read(args.run / "manifest.json")["payload"]["configuration"]["settings"]["LLM_MODEL"],
              "cases": len(rows), "answered": sum(row["outcome"] == "answered" for row in rows),
              "judge_calls": judge.calls, "summary": summary, "rows": rows}
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
