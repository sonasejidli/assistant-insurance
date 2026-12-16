"""The dependency rule: imports between layers point inward only. Also keeps deployment versions in step."""

import ast
from pathlib import Path
import re
import sys
import tempfile
import unittest


APP = Path(__file__).resolve().parents[1] / "App"
# Each layer may import these App packages. Only main, bootstrap and prepare_index may connect all layers.
ALLOWED = {
    "domain": {"domain"},
    "application": {"domain", "application"},
    "infrastructure": {"domain", "application", "infrastructure"},
    "presentation": {"domain", "application", "presentation"},
}
# Third-party packages an inner layer may use. Application models validate structured model replies.
THIRD_PARTY = {"domain": set(), "application": {"pydantic"}}


def imported_modules(path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
        if isinstance(node, ast.Import):
            yield from ((alias.name, node.lineno) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                yield "." * node.level + (node.module or ""), node.lineno
            elif node.module == "App":
                yield from ((f"App.{alias.name}", node.lineno) for alias in node.names)
            else:
                yield node.module, node.lineno


def violations(app):
    found = []
    for layer, allowed in ALLOWED.items():
        for path in sorted((app / layer).rglob("*.py")):
            for module, line in imported_modules(path):
                root, _, rest = module.partition(".")
                if root in {"App", ""}:
                    valid = root == "App" and rest.split(".")[0] in allowed
                elif root == "evaluation":
                    valid = False
                else:
                    valid = (layer not in THIRD_PARTY or root in sys.stdlib_module_names
                             or root in THIRD_PARTY[layer])
                if not valid:
                    found.append(f"{path.relative_to(app).as_posix()}:{line} imports {module}")
    return found


class DeploymentTests(unittest.TestCase):
    def test_ci_and_production_use_the_same_qdrant_version_as_the_client(self):
        root = APP.parent
        pattern = r"image: (qdrant/qdrant:v([\d.]+)@sha256:[0-9a-f]{64})\n"
        images = {tuple(found) for name in ("docker-compose.yml", ".github/workflows/regression.yml")
                  for found in re.findall(pattern, (root / name).read_text(encoding="utf-8"))}
        self.assertEqual(len(images), 1)
        (_, version), = images
        self.assertIn(f"qdrant-client=={version} ", (APP / "requirements.lock").read_text(encoding="utf-8"))


class ArchitectureTests(unittest.TestCase):
    def test_layers_import_inward_only(self):
        self.assertEqual(violations(APP), [])

    def test_only_the_retrieval_adapters_import_the_qdrant_client(self):
        importers = {path.relative_to(APP).parent.as_posix() for path in APP.rglob("*.py") if ".venv" not in path.parts
                     for module, _ in imported_modules(path) if module.split(".")[0] == "qdrant_client"}
        self.assertEqual(importers, {"infrastructure/retrieval"})

    def test_outward_imports_are_detected(self):
        cases = {
            "domain/a.py": ["import pydantic", "from App.application import ports", "from App import settings",
                            "def late():\n    from App.infrastructure.llm import openrouter"],
            "application/a.py": ["import fastapi", "from App.infrastructure.config import settings", "from ..domain import x"],
            "infrastructure/a.py": ["from App.presentation import schemas", "from App import bootstrap"],
            "presentation/a.py": ["from App.infrastructure.retrieval import qdrant_index", "from evaluation import rag_run"],
        }
        for name, statements in cases.items():
            for statement in statements:
                with self.subTest(name=name, statement=statement), tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / name
                    path.parent.mkdir()
                    path.write_text(statement, encoding="utf-8")
                    self.assertEqual(len(violations(Path(directory))), 1)

    def test_inward_imports_are_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "application" / "a.py"
            path.parent.mkdir()
            path.write_text("import json\nfrom pydantic import BaseModel\nfrom App.domain.legal import passages\n", encoding="utf-8")
            self.assertEqual(violations(Path(directory)), [])


if __name__ == "__main__":
    unittest.main()
