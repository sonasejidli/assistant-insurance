"""The JSON catalogs are read on request and handed to the domain, which keeps no copy of its own."""

import json
from pathlib import Path
import subprocess
import sys
import unittest

from App.modules.rag.domain.answers.templates import ReplyTemplates
from App.modules.rag.domain.language import lexical
from App.modules.rag.domain.language.terminology import InsuranceTerminology
from App.modules.rag.infrastructure.config import catalogs


ROOT = Path(__file__).resolve().parents[3]
# Records every file that Python opens while it imports the domain, the application layer and the catalogs.
IMPORT_PROBE = """
import importlib, json, pathlib, sys
opened = []
sys.addaudithook(lambda event, args: opened.append(str(args[0])) if event == "open" else None)
root = pathlib.Path("App/modules/rag")
for layer in ("domain", "application"):
    for path in sorted((root / layer).rglob("*.py")):
        importlib.import_module(".".join(path.with_suffix("").parts))
catalogs = importlib.import_module("App.modules.rag.infrastructure.config.catalogs")
before = [name for name in opened if name.endswith(".json")]
catalogs.terminology()
print(json.dumps({"import": before, "call": [pathlib.Path(name).name for name in opened if name.endswith(".json")]}))
"""


class CatalogTests(unittest.TestCase):
    def test_imports_read_no_catalog(self):
        result = subprocess.run([sys.executable, "-B", "-c", IMPORT_PROBE], cwd=ROOT, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout.splitlines()[-1]), {"import": [], "call": ["insurance-terminology.json"]})

    def test_each_call_returns_an_independent_object(self):
        first, second = catalogs.reply_templates(), catalogs.reply_templates()
        first.data["az"] = {}
        self.assertTrue(second.data["az"])
        self.assertTrue(second.get_clarification("az"))
        self.assertIsNot(catalogs.terminology(), catalogs.terminology())


class SuppliedDataTests(unittest.TestCase):
    def test_two_dictionaries_do_not_affect_each_other(self):
        renewal = InsuranceTerminology({"concepts": {"renewal": {"aliases": ["müqavilənin yenilənməsi"]}}, "expressions": []})
        refund = InsuranceTerminology({"concepts": {"refund": {"aliases": ["müqavilənin yenilənməsi"]}}, "expressions": []})
        question = "Müqavilənin yenilənməsi"
        for dictionary, present, absent in ((renewal, "renewal", "refund"), (refund, "refund", "renewal")):
            tokens, _ = lexical.lexical_query(question, dictionary)
            self.assertIn(lexical.concept_token(present), tokens)
            self.assertNotIn(lexical.concept_token(absent), tokens)

    def test_templates_need_the_default_language(self):
        with self.assertRaises(ValueError):
            ReplyTemplates({"en": {}})


if __name__ == "__main__":
    unittest.main()
