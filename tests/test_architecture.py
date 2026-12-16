"""Module and layer boundaries. Also keeps deployment versions in step."""

import ast
from pathlib import Path
import re
import sys
import tempfile
import unittest


APP = Path(__file__).resolve().parents[1] / "App"
# Each layer may import these layers of its own module and of App.shared.
LAYERS = {
    "domain": {"domain"},
    "application": {"domain", "application"},
    "infrastructure": {"domain", "application", "infrastructure"},
    "presentation": {"domain", "application", "presentation"},
}
# The files other code may import. They connect the layers of their module.
PUBLIC = {"users": {"module"}, "premiums": {"module"}, "rag": {"module", "prepare_index"}}
ENTRY_POINTS = {"main", "bootstrap", "prepare_index", "migrate"}
# Third-party packages an inner layer may use. Application models validate structured model replies.
THIRD_PARTY = {"domain": set(), "application": {"pydantic"}}
# The only place that may use each storage client.
DRIVERS = {"qdrant_client": "modules/rag/infrastructure/retrieval", "psycopg": "modules/users/infrastructure",
           "redis": "modules/rag/infrastructure/cache"}


def source_files(app):
    return sorted(path for path in app.rglob("*.py") if ".venv" not in path.parts)


def imported_modules(path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
        if isinstance(node, ast.Import):
            yield from ((alias.name, node.lineno) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                yield "." * node.level + (node.module or ""), node.lineno
            else:
                # Naming each imported item also covers `from App.modules.users import infrastructure`.
                yield from ((f"{node.module}.{alias.name}", node.lineno) for alias in node.names)


def locate(parts):
    """Split a path below App into its owner, its layer or public file, and whether that place is known."""
    if parts[0] == "modules" and len(parts) > 2 and parts[1] in PUBLIC:
        return parts[1], parts[2], parts[2] in LAYERS or parts[2] in PUBLIC[parts[1]]
    if parts[0] == "shared" and len(parts) > 1:
        return "shared", parts[1], parts[1] in LAYERS
    return None, parts[0], parts[0] in ENTRY_POINTS


def allowed(source, target):
    owner, place, known = source
    target_owner, target_place, target_known = target
    if not known or not target_known:
        return False
    if owner is None:  # entry points see public interfaces only
        return target_owner is None or target_place in PUBLIC.get(target_owner, ())
    if target_owner not in {owner, "shared"}:
        return False
    return target_place in LAYERS if place not in LAYERS else target_place in LAYERS[place]


def violations(app):
    found = []
    for path in source_files(app):
        relative = path.relative_to(app)
        source = locate(relative.with_suffix("").parts)
        if not source[2]:
            found.append(f"{relative.as_posix()} is outside the known modules and layers")
            continue
        for module, line in imported_modules(path):
            root, _, rest = module.partition(".")
            if root == "App":
                valid = allowed(source, locate(rest.split(".")))
            elif root in {"", "evaluation", "tests"}:
                valid = False
            else:
                valid = (source[1] not in THIRD_PARTY or root in sys.stdlib_module_names
                         or root in THIRD_PARTY[source[1]])
            if not valid:
                found.append(f"{relative.as_posix()}:{line} imports {module}")
    return found


class DeploymentTests(unittest.TestCase):
    def images(self, name):
        """Find the pinned image in the production and CI files, which have to agree."""
        files = [(APP.parent / path).read_text(encoding="utf-8")
                 for path in ("docker-compose.yml", ".github/workflows/regression.yml")]
        found = [set(re.findall(rf"image: ({name}@sha256:[0-9a-f]{{64}})\n", text)) for text in files]
        self.assertEqual(len(found[0]), 1)
        self.assertEqual(found[0], found[1])
        return found[0]

    def test_ci_and_production_use_the_same_storage_images(self):
        for name in ("postgres", "redis"):
            with self.subTest(name=name):
                self.images(rf"{name}:([\w.-]+)")

    def test_ci_and_production_use_the_same_qdrant_version_as_the_client(self):
        (_, version), = self.images(r"qdrant/qdrant:v([\d.]+)")
        self.assertIn(f"qdrant-client=={version} ", (APP / "requirements.lock").read_text(encoding="utf-8"))


class ArchitectureTests(unittest.TestCase):
    def check(self, name, statement):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(statement, encoding="utf-8")
            return violations(Path(directory))

    def test_modules_and_layers_respect_their_boundaries(self):
        self.assertEqual(violations(APP), [])

    def test_every_module_is_registered(self):
        self.assertEqual({path.name for path in (APP / "modules").iterdir() if path.is_dir() and path.name != "__pycache__"},
                         set(PUBLIC))

    def test_only_the_storage_adapters_import_the_storage_clients(self):
        for driver, place in DRIVERS.items():
            importers = {path.relative_to(APP).parent.as_posix() for path in source_files(APP)
                         for module, _ in imported_modules(path) if module.split(".")[0] == driver}
            with self.subTest(driver=driver):
                self.assertEqual(importers, {place})

    def test_forbidden_imports_are_detected(self):
        cases = {
            # Layers
            "modules/rag/domain/a.py": [
                "import pydantic", "from App.modules.rag.application import ports", "from App.modules.rag import application",
                "from App.shared.application import errors",
                "def late():\n    from App.modules.rag.infrastructure.llm import openrouter"],
            "modules/rag/application/a.py": [
                "import fastapi", "import qdrant_client", "from App.modules.rag.infrastructure.config import settings",
                "from ..domain import x"],
            "modules/rag/infrastructure/a.py": ["from App.modules.rag.presentation import schemas",
                                                "from App.modules.rag import module"],
            "modules/users/presentation/a.py": ["from App.modules.users.infrastructure import settings",
                                                "from evaluation import rag_run"],
            # Modules
            "modules/users/application/a.py": ["from App.modules.rag.domain import fingerprint", "from App.modules.rag import module",
                                               "import App.modules.premiums.domain.premium", "from App import bootstrap"],
            "modules/premiums/module.py": ["from App.modules.rag.module import disclaimer",
                                           "from App.modules.users.infrastructure import settings"],
            "shared/infrastructure/a.py": ["from App.modules.users.infrastructure import settings"],
            "bootstrap.py": ["from App.modules.users.infrastructure import sqlite_accounts",
                             "from App.modules.rag.application.use_cases.ask_question import AskQuestion"],
            # Unknown places
            "modules/contracts/domain/a.py": [""], "modules/users/helpers.py": [""], "domain/a.py": [""],
        }
        for name, statements in cases.items():
            for statement in statements:
                with self.subTest(name=name, statement=statement):
                    self.assertEqual(len(self.check(name, statement)), 1)

    def test_permitted_imports_are_accepted(self):
        cases = {
            "modules/rag/application/a.py": "import json\nfrom pydantic import BaseModel\n"
                                            "from App.modules.rag.domain.legal import passages\nfrom App.shared.application import errors\n",
            "modules/rag/module.py": "from fastapi import APIRouter\nfrom App.modules.rag.infrastructure.llm import gemini\n",
            "bootstrap.py": "from App.modules.users import module\nfrom App.modules.rag.module import disclaimer\n",
        }
        for name, statement in cases.items():
            with self.subTest(name=name):
                self.assertEqual(self.check(name, statement), [])


if __name__ == "__main__":
    unittest.main()
