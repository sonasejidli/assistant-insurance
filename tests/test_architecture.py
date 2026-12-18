"""Module and layer boundaries, and the contracts between ports and adapters. Also keeps deployment versions in step."""

import ast
import builtins
from collections.abc import Callable
from importlib import import_module
import inspect
from pathlib import Path
import re
import sys
import tempfile
from types import ModuleType, UnionType
from typing import Any, Generic, Protocol, Union, get_args, get_origin, get_type_hints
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
PUBLIC = {"agents": {"module"}, "users": {"module"}, "rag": {"module", "prepare_index"}}
# Every module may import App.shared, so business logic there would belong to nobody. Only these technical files are allowed.
# Code that knows about claims, contracts, laws or accounts goes into the module that owns the subject.
# infrastructure/postgres holds the connection pool of a process and knows no table.
# infrastructure/telemetry reports spans, metrics and logs, and infrastructure/llm_tracing holds the one Langfuse client
# of a process. Both know names, ids, counts and durations, and nothing about what a claim or a question means.
SHARED = {"application/errors", "infrastructure/environment", "infrastructure/postgres", "infrastructure/telemetry",
          "infrastructure/llm_tracing", "presentation/errors"}
ENTRY_POINTS = {"main", "bootstrap", "prepare_index", "migrate", "worker"}
# What a process is told once at its start, by the file that starts it. bootstrap.py still sees module files only.
ENTRY_SHARED = {"App.shared.infrastructure.telemetry"}
# Third-party packages each place may use. Application models validate structured model replies.
# Infrastructure may use any package except those reserved below.
THIRD_PARTY = {"domain": set(), "application": {"pydantic"}, "presentation": {"fastapi", "starlette", "pydantic"},
               "module": {"fastapi"}, "bootstrap": {"fastapi"}}
# The only places that may use each client of a storage or tool server.
DRIVERS = {"qdrant_client": {"modules/rag/infrastructure/retrieval"},
           "psycopg": {"modules/users/infrastructure", "modules/agents/infrastructure/persistence", "shared/infrastructure"},
           "psycopg_pool": {"shared/infrastructure"},
           "redis": {"modules/rag/infrastructure/cache"}, "mcp": {"modules/agents/infrastructure/mcp"},
           "pika": {"modules/agents/infrastructure/messaging"},
           # Everything else reports through the two shared files, which decide what may leave the process.
           "opentelemetry": {"shared/infrastructure"}, "langfuse": {"shared/infrastructure"}}
LLM = {"modules/rag/infrastructure/llm", "modules/agents/infrastructure/llm"}
GRAPH = {"modules/rag/infrastructure", "modules/agents/infrastructure/graph"}
MIGRATIONS = {"modules/users/infrastructure", "modules/agents/infrastructure/persistence"}
RESERVED = {
    **DRIVERS, "sqlalchemy": MIGRATIONS, "alembic": MIGRATIONS,
    **dict.fromkeys(("openrouter", "langchain_openrouter", "google", "openai", "langchain_openai", "anthropic",
                     "langchain_anthropic", "litellm", "mistralai", "cohere", "groq", "ollama"), LLM),
    **dict.fromkeys(("langchain", "langchain_core"), GRAPH | LLM), "langgraph": GRAPH,
}

# The domain computes. It may use these parts of the standard library, none of which loads code or reaches
# a file, the network, a database or the environment.
DOMAIN_LIBRARY = {
    "collections", "dataclasses", "datetime", "decimal", "enum", "fractions", "functools", "hashlib", "itertools", "json",
    "logging", "math", "operator", "pathlib.PurePath", "re", "statistics", "string", "typing", "unicodedata",
    "urllib.parse", "uuid", "xml.etree.ElementTree",
}
DOMAIN_FORBIDDEN_NAMES = {"__import__", "__builtins__", "breakpoint", "compile", "eval", "exec", "input", "open", "print"}
# Members that do the same on an object the domain was given or through a permitted library.
DOMAIN_FORBIDDEN_MEMBERS = {
    "import_module", "environ", "getenv", "urlopen", "execute", "open", "iterdir", "read_text", "read_bytes", "write_text",
    "write_bytes", "FileHandler", "basicConfig", "iterparse",
}
DOMAIN_FORBIDDEN_CALLS = {"ElementTree.parse", "ElementTree.ElementTree"}

# main.py and bootstrap.py only connect modules: imports, functions, calls and assignments. Every other syntax is logic.
WIRING = (
    ast.Module, ast.Import, ast.ImportFrom, ast.alias, ast.FunctionDef, ast.AsyncFunctionDef, ast.arguments, ast.arg,
    ast.With, ast.AsyncWith, ast.withitem, ast.Expr, ast.Yield, ast.Return, ast.Assign, ast.AnnAssign, ast.Call,
    ast.keyword, ast.Attribute, ast.Name, ast.Constant, ast.expr_context,
)
# A module.py file, which bootstrap.py calls, also builds objects, opens what is configured and includes several routers.
MODULE_WIRING = (*WIRING, ast.ClassDef, ast.If, ast.For, ast.Tuple, ast.Compare, ast.Is, ast.IsNot, ast.Raise)

# What implements each port. Every protocol and callable type in a ports.py file has to appear here.
PORTS = {
    "App.modules.rag.application.ports": {
        "LanguageModel": "App.modules.rag.infrastructure.llm.openrouter:OpenRouterModel",
        "DraftModel": "App.modules.rag.infrastructure.llm:gemini",
        "FailureReporter": "App.modules.rag.infrastructure.llm.failures:provider_failure",
        "VectorIndex": "App.modules.rag.infrastructure.retrieval.qdrant_index:QdrantIndex",
        "PreparedIndex": "App.modules.rag.infrastructure.retrieval.qdrant_index:QdrantIndex",
        "LexicalIndex": "App.modules.rag.infrastructure.retrieval.bm25:RetrievalBM25",
        "SearchPipeline": "App.modules.rag.infrastructure.retrieval.text_retriever:TracedPipeline",
        "Retriever": "App.modules.rag.infrastructure.retrieval.text_retriever:TextRetriever",
        "PreparedRetriever": "App.modules.rag.infrastructure.retrieval.text_retriever:TextRetriever",
        "RetrieverProvider": "App.modules.rag.module:CurrentRetriever",
        "Cache": "App.modules.rag.infrastructure.cache.redis_cache:RedisCache",
        "DocumentFiles": "App.modules.rag.infrastructure.persistence.document_files:PdfFiles",
        "LegalCatalogs": "App.modules.rag.infrastructure.config:catalogs",
        "TraceExporter": "App.modules.rag.infrastructure.telemetry.langfuse_export:export_trace",
        # Values that other ports return, so there is no class to compare. Pyright checks them.
        "Chat": None, "Scores": None,
    },
    "App.modules.agents.application.ports": {
        "AgentModel": "App.modules.agents.infrastructure.llm.openrouter:OpenRouterAgentModel",
        "LegalSearch": "App.modules.agents.infrastructure.rag.legal_search:RagLegalSearch",
        "ToolGateway": "App.modules.agents.infrastructure.mcp.gateway:McpToolGateway",
        "Workflow": "App.modules.agents.infrastructure.graph.workflow:LangGraphWorkflow",
        "AnalysisRepository": "App.modules.agents.infrastructure.persistence.postgres_analyses:PostgresAnalyses",
        "EventPublisher": "App.modules.agents.infrastructure.messaging.publisher:RabbitPublisher",
        "Outbox": "App.modules.agents.infrastructure.persistence.postgres_outbox:PostgresOutbox",
        "OutboxBatch": "App.modules.agents.infrastructure.persistence.postgres_outbox:PostgresBatch",
        # The broker adapter calls this one, and a use case implements it.
        "EventHandler": "App.modules.agents.application.use_cases.run_analysis:RunAnalysis",
        "StepLog": "App.modules.agents.infrastructure.telemetry.step_log:log_step",
    },
    "App.modules.users.application.ports": {
        "AccountStore": "App.modules.users.infrastructure.postgres_accounts:PostgresAccountStore",
        "AccountRepository": "App.modules.users.infrastructure.postgres_accounts:PostgresAccounts",
    },
}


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
    if parts[0] == "shared" and len(parts) > 2:
        return "shared", parts[1], "/".join(parts[1:3]) in SHARED
    return None, parts[0], parts[0] in ENTRY_POINTS


def allowed(source, target):
    owner, place, known = source
    target_owner, target_place, target_known = target
    if not known or not target_known:
        return False
    if place == "bootstrap":  # it calls only module.py files, which are checked for logic like itself
        return target_place == "module"
    if owner is None:  # other entry points see public interfaces only
        return target_owner is None or target_place in PUBLIC.get(target_owner, ())
    if target_owner not in {owner, "shared"}:
        return False
    return target_place in LAYERS if place not in LAYERS else target_place in LAYERS[place]


def within(name, permitted):
    return any(name == item or name.startswith(item + ".") for item in permitted)


def domain_effects(tree):
    """Yield code that loads other code or performs I/O without importing anything."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in DOMAIN_FORBIDDEN_NAMES:
            yield node.id, node.lineno
        elif isinstance(node, ast.Attribute) and (
                node.attr in DOMAIN_FORBIDDEN_MEMBERS or ast.unparse(node) in DOMAIN_FORBIDDEN_CALLS):
            yield ast.unparse(node), node.lineno


def executed(node, inside_raise=False):
    """Walk the code that runs. Annotations do not, and raising an error calls its class without being logic."""
    if not isinstance(node, ast.Call) or not inside_raise:
        yield node
    for name, value in ast.iter_fields(node):
        if name not in {"annotation", "returns"}:
            for child in value if isinstance(value, list) else [value]:
                if isinstance(child, ast.AST):
                    yield from executed(child, isinstance(node, ast.Raise))


def wiring_logic(tree, permitted):
    """Yield everything that does more than connect objects."""
    for node in executed(tree):
        if not isinstance(node, permitted):
            yield type(node).__name__, getattr(node, "lineno", 0)
        elif isinstance(node, ast.Constant) and type(node.value) in {int, float, complex}:
            yield f"the number {node.value}", node.lineno
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and hasattr(builtins, node.func.id):
            yield f"{node.func.id}()", node.lineno
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # A route or handler registered here would hold behavior that belongs to a module.
            yield from ((f"@{ast.unparse(item)}", item.lineno) for item in node.decorator_list if not isinstance(item, ast.Name))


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
                valid = allowed(source, locate(rest.split("."))) or (
                    source[0] is None and source[1] != "bootstrap" and within(module, ENTRY_SHARED))
            elif root in {"", "evaluation", "tests"}:
                valid = False
            elif root in sys.stdlib_module_names:
                valid = source[1] != "domain" or within(module, DOMAIN_LIBRARY)
            else:
                valid = ((source[1] not in THIRD_PARTY or root in THIRD_PARTY[source[1]])
                         and (root not in RESERVED or any(map(relative.is_relative_to, RESERVED[root]))))
            if not valid:
                found.append(f"{relative.as_posix()}:{line} imports {module}")
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        if source[1] == "domain":
            found.extend(f"{relative.as_posix()}:{line} uses {name}" for name, line in domain_effects(tree))
        permitted = {"main": WIRING, "bootstrap": WIRING, "module": MODULE_WIRING}.get(source[1])
        if permitted:
            found.extend(f"{relative.as_posix()}:{line} contains logic: {name}" for name, line in wiring_logic(tree, permitted))
    return found


def load(location):
    module, _, name = location.partition(":")
    parent = import_module(module)
    return getattr(parent, name) if hasattr(parent, name) else import_module(f"{module}.{name}")


def is_protocol(item):
    return getattr(item, "_is_protocol", False)


def data_members(implementation):
    """Names that instances of a class hold: annotated, defined in the body, or assigned to self in a method."""
    names = set(dir(implementation))
    for owner in implementation.__mro__:
        if owner in {object, Generic}:
            continue
        names.update(owner.__dict__.get("__annotations__", {}))
        for node in ast.walk(ast.parse(inspect.cleandoc("\n" + inspect.getsource(owner)))):
            if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) and ast.unparse(node.value) == "self":
                names.add(node.attr)
    return names


def choices(hint):
    return get_args(hint) if get_origin(hint) in {Union, UnionType} else (hint,)


def accepts(wider, narrower):
    """Tell whether a value of one type can stand for the other. Says yes when only a type checker could decide."""
    if wider is Any or narrower is Any:
        return True
    if len(choices(narrower)) > 1 or len(choices(wider)) > 1:
        return all(any(accepts(item, option) for item in choices(wider)) for option in choices(narrower))
    if is_protocol(get_origin(wider) or wider) or is_protocol(get_origin(narrower) or narrower):
        return type(None) not in {wider, narrower}
    if wider == narrower:
        return True
    origins = [get_origin(hint) or hint for hint in (wider, narrower)]
    if not all(isinstance(origin, type) for origin in origins) or not issubclass(origins[1], origins[0]):
        return False
    arguments = get_args(wider), get_args(narrower)
    return not all(arguments) or (len(arguments[0]) == len(arguments[1]) and all(map(accepts, *arguments)))


def signature_problems(port, implementation):
    """Compare two functions without their self argument. Each call the port permits has to work."""
    wanted, offered = (inspect.signature(item).parameters for item in (port, implementation))
    wanted, offered = ({name: item for name, item in group.items() if name != "self"} for group in (wanted, offered))
    expected, actual = get_type_hints(port), get_type_hints(implementation)
    positional = [name for name, item in offered.items() if item.kind in {item.POSITIONAL_ONLY, item.POSITIONAL_OR_KEYWORD}]
    index = 0
    for name, parameter in wanted.items():
        if parameter.kind is parameter.POSITIONAL_ONLY:
            name = positional[index] if index < len(positional) else name
        match = offered.get(name)
        if match is None:
            yield f"does not accept {parameter.name}"
            continue
        if parameter.kind is parameter.KEYWORD_ONLY:
            if match.kind is match.POSITIONAL_ONLY:
                yield f"does not accept {name} by keyword"
        else:
            if positional[index:index + 1] != [name]:
                yield f"does not accept {name} in position {index + 1}"
            if parameter.kind is parameter.POSITIONAL_OR_KEYWORD and match.kind is match.POSITIONAL_ONLY:
                yield f"does not accept {name} by keyword"
            index += 1
        if parameter.default is not parameter.empty and match.default is match.empty:
            yield f"requires {name}"
        if not accepts(actual.get(name, Any), expected.get(parameter.name, Any)):
            yield f"takes {name} as {actual[name]}, not {expected[parameter.name]}"
        offered = {key: item for key, item in offered.items() if key != name}
    yield from (f"requires an extra argument {name}" for name, item in offered.items()
                if item.default is item.empty and item.kind not in {item.VAR_POSITIONAL, item.VAR_KEYWORD})
    if not accepts(expected.get("return", Any), actual.get("return", Any)):
        yield f"returns {actual['return']}, not {expected['return']}"


def contract_problems(port, implementation):
    """Compare an implementation, which may be a class, a function or a module, with its port."""
    if get_origin(port) is Callable:
        arguments, result = get_args(port)
        result = type(None) if result is None else result
        function = implementation.__call__ if inspect.isclass(implementation) else implementation
        own = [None] if inspect.isclass(implementation) else []
        try:
            inspect.signature(function).bind(*own, *arguments)
        except TypeError as exc:
            return [str(exc)]
        returned = get_type_hints(function).get("return", Any)
        return [] if accepts(result, returned) else [f"returns {returned}, not {result}"]
    problems = []
    present = data_members(implementation) if inspect.isclass(implementation) else set(dir(implementation))
    for name in sorted(port.__protocol_attrs__):
        member = inspect.getattr_static(port, name, None)
        if name == "__call__" and inspect.isfunction(implementation):
            match = implementation
        elif name not in present:
            problems.append(f"{name} is missing")
            continue
        else:
            match = inspect.getattr_static(implementation, name, None)
        if not inspect.isfunction(member):  # data, which an implementation may store or compute
            if inspect.isfunction(match):
                problems.append(f"{name} is a method, not data")
            elif isinstance(member, property) and isinstance(match, property):
                expected, actual = (get_type_hints(item.fget).get("return", Any) for item in (member, match))
                if not accepts(expected, actual):
                    problems.append(f"{name} is {actual}, not {expected}")
        elif not callable(match):
            problems.append(f"{name} is not a method")
        else:
            problems.extend(f"{name} {problem}" for problem in signature_problems(member, match))
    return problems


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
        for name in ("postgres", "redis", "rabbitmq"):
            with self.subTest(name=name):
                self.images(rf"{name}:([\w.-]+)")

    def test_the_image_holds_every_entry_point(self):
        dockerfile = (APP.parent / "Dockerfile").read_text(encoding="utf-8")
        copied = set(re.findall(r"App/(\w+)\.py", next(line for line in dockerfile.splitlines() if "App/main.py" in line)))
        self.assertEqual(copied, ENTRY_POINTS)

    def test_every_package_is_pinned(self):
        lock = (APP / "requirements.lock").read_text(encoding="utf-8")
        self.assertRegex(lock, r"(?m)^pika==[\d.]+ \\$")
        self.assertIn("pika==", (APP / "requirements.txt").read_text(encoding="utf-8"))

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

    def test_shared_holds_only_the_listed_technical_files(self):
        self.assertEqual({path.relative_to(APP / "shared").with_suffix("").as_posix() for path in source_files(APP / "shared")}, SHARED)
        for name in ("domain/claims", "application/premiums", "infrastructure/accounts", "presentation/routes", "rules"):
            with self.subTest(name=name):
                self.assertEqual(len(self.check(f"shared/{name}.py", "")), 1)

    def test_only_the_storage_adapters_import_the_storage_clients(self):
        for driver, places in DRIVERS.items():
            importers = {path.relative_to(APP).parent.as_posix() for path in source_files(APP)
                         for module, _ in imported_modules(path) if module.split(".")[0] == driver}
            with self.subTest(driver=driver):
                self.assertEqual(importers, places)

    def test_forbidden_imports_are_detected(self):
        cases = {
            # Layers
            "modules/rag/domain/a.py": [
                "import pydantic", "from App.modules.rag.application import ports", "from App.modules.rag import application",
                "from App.shared.application import errors",
                "def late():\n    from App.modules.rag.infrastructure.llm import openrouter",
                # Dynamic imports
                "import importlib", "from importlib import import_module", "import pkgutil", "x = __import__('numpy')",
                "exec('import numpy')", "run = eval",
                # Files
                "x = open('catalog.json')", "from pathlib import Path", "import pathlib", "import shutil", "import io",
                "def read(path):\n    return path.read_text()", "import logging\nx = logging.FileHandler('x')",
                "from xml.etree import ElementTree\nx = ElementTree.parse('x.xml')",
                # Network, databases and the environment
                "import socket", "import urllib.request", "from urllib import request", "import http.client", "import requests",
                "import sqlite3", "import sqlalchemy", "def save(db):\n    db.execute('')",
                "import os", "from os import environ", "import sys", "import subprocess"],
            "modules/rag/application/a.py": [
                "import fastapi", "import qdrant_client", "import sqlalchemy", "import openrouter", "from google import genai",
                "import langchain_core", "from App.modules.rag.infrastructure.config import settings",
                "from ..domain import x"],
            "modules/rag/infrastructure/a.py": ["from App.modules.rag.presentation import schemas",
                                                "from App.modules.rag import module", "import sqlalchemy"],
            "modules/rag/infrastructure/retrieval/a.py": ["import openrouter", "from google import genai", "import openai",
                                                          "import redis"],
            "modules/rag/infrastructure/llm/a.py": ["import qdrant_client", "from sqlalchemy.orm import Session"],
            "modules/rag/presentation/a.py": ["import openrouter", "import anthropic", "import sqlalchemy", "import httpx"],
            "modules/users/infrastructure/a.py": ["import langchain_openrouter", "import langgraph"],
            "modules/users/presentation/a.py": ["from App.modules.users.infrastructure import settings",
                                                "from evaluation import rag_run", "import sqlalchemy", "import alembic"],
            # The agents reach LangGraph, MCP, Qdrant and the message broker only through their ports
            **{f"modules/agents/{layer}/a.py": [
                "import langgraph", "from langgraph.types import interrupt", "import mcp", "from mcp.client import stdio",
                "import qdrant_client", "import langchain_core", "import psycopg", "import pika",
                "from pika import exceptions", "from pika.adapters import thread_safe_connection", "import aio_pika", "import celery",
                "import kombu", "from App.modules.agents.infrastructure.messaging import consumer",
                "from App.modules.agents.infrastructure.graph import workflow", "from App.modules.rag import module",
                "from App.modules.rag.domain.legal import passages"] for layer in ("domain", "application", "presentation")},
            "modules/agents/infrastructure/graph/a.py": ["import mcp", "import qdrant_client", "import langchain_openrouter",
                                                         "import pika", "import psycopg"],
            "modules/agents/infrastructure/persistence/a.py": ["import pika", "import langgraph"],
            "modules/agents/infrastructure/messaging/a.py": ["import psycopg", "import langgraph", "import mcp"],
            "modules/rag/infrastructure/a.py": ["import pika"], "modules/users/infrastructure/a.py": ["import pika"],
            "modules/agents/module.py": ["import pika", "import psycopg"], "worker.py": ["import pika"],
            "modules/agents/infrastructure/rag/a.py": ["from App.modules.rag import module", "import qdrant_client", "import langgraph"],
            "modules/agents/infrastructure/mcp/a.py": ["import langgraph", "import psycopg"],
            "modules/rag/infrastructure/cache/a.py": ["import mcp"],
            # Telemetry leaves the process only through the shared files, which decide what may be reported.
            "modules/agents/infrastructure/messaging/b.py": ["from opentelemetry import trace", "import langfuse"],
            "modules/rag/infrastructure/telemetry/a.py": ["from langfuse import get_client", "import opentelemetry.sdk.trace"],
            "modules/agents/application/b.py": ["from App.shared.infrastructure import telemetry", "import opentelemetry"],
            "modules/agents/domain/b.py": ["from App.shared.infrastructure import telemetry"],
            "main.py": ["from App.shared.infrastructure import postgres", "from App.shared.infrastructure.llm_tracing import client",
                        "import opentelemetry"],
            # Modules
            "modules/users/application/a.py": ["from App.modules.rag.domain import fingerprint", "from App.modules.rag import module",
                                               "import App.modules.rag.domain.fingerprint", "from App import bootstrap"],
            "modules/rag/module.py": ["from App.modules.users.module import create_router",
                                      "from App.modules.users.infrastructure import settings",
                                      "import openrouter", "import sqlalchemy"],
            "shared/infrastructure/environment.py": ["from App.modules.users.infrastructure import settings"],
            "bootstrap.py": ["from App.modules.users.infrastructure import sqlite_accounts",
                             "from App.modules.rag.application.use_cases.ask_question import AskQuestion",
                             "import sqlalchemy", "import openrouter", "from App.modules.rag import prepare_index",
                             "from App.shared.infrastructure import telemetry",
                             "from App.modules.rag.prepare_index import main"],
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
            "modules/rag/domain/a.py": "from pathlib import PurePath\nfrom urllib.parse import urlsplit\nfrom xml.etree import ElementTree\n"
                                       "import re\nx = re.compile('a')\ny = ElementTree.fromstring('<a/>')\nz = PurePath('a').stem\n",
            "modules/rag/infrastructure/llm/a.py": "from google import genai\nfrom langchain_core import runnables\nimport os\n",
            "modules/rag/infrastructure/retrieval/a.py": "import langgraph\nimport qdrant_client\nimport numpy\n",
            "modules/agents/application/a.py": "from pydantic import BaseModel\nfrom App.modules.agents.domain import state\n",
            "modules/agents/infrastructure/graph/a.py": "from langgraph.types import interrupt\nfrom langchain_core import runnables\n",
            "modules/agents/infrastructure/mcp/a.py": "from mcp import Client\n",
            "modules/agents/infrastructure/messaging/a.py": "import pika\nfrom pika.adapters import thread_safe_connection\n"
                                                            "from App.modules.agents.application import ports\n",
            "modules/agents/domain/a.py": "from uuid import uuid4\nfrom datetime import datetime\nfrom dataclasses import dataclass\n",
            "worker.py": "import argparse\nfrom App.modules.agents import module\nfrom App import bootstrap\n"
                         "from App.shared.infrastructure import telemetry\n",
            "main.py": "from App.bootstrap import create_app\nfrom App.shared.infrastructure import telemetry\n",
            "modules/agents/infrastructure/messaging/b.py": "from App.shared.infrastructure import telemetry\n",
            "shared/infrastructure/telemetry.py": "from opentelemetry import trace\n",
            "shared/infrastructure/llm_tracing.py": "from langfuse import Langfuse\nfrom opentelemetry.sdk.trace import TracerProvider\n",
            "modules/users/infrastructure/migrations/a.py": "import alembic\nimport sqlalchemy\n",
            "modules/users/presentation/a.py": "from fastapi import APIRouter\nfrom starlette.datastructures import State\nimport pydantic\n",
            "modules/rag/module.py": "from fastapi import APIRouter\nfrom App.modules.rag.infrastructure.llm import gemini\n",
            "bootstrap.py": "from App.modules.users import module\nfrom App.modules.rag.module import create_router\n",
        }
        for name, statement in cases.items():
            with self.subTest(name=name):
                self.assertEqual(self.check(name, statement), [])

    def test_logic_in_bootstrap_is_detected(self):
        for code in (
            "def premium(base, rate):\n    return base * rate",
            "def create(app):\n    if app:\n        return app",
            "def create(items):\n    for item in items:\n        item.start()",
            "def create(app):\n    try:\n        app.start()\n    finally:\n        app.stop()",
            "class Service:\n    pass",
            "choose = lambda value: value",
            "names = [item.name for item in modules]",
            "def total(items):\n    return sum(items)",
            "def ready(app):\n    return app.started and app.healthy",
            "def ready(count):\n    return count > 1",
            "def title(name):\n    return f'{name}'",
            "def create(app):\n    @app.get('/health')\n    def health():\n        return app.state",
        ):
            with self.subTest(code=code):
                found = self.check("bootstrap.py", code)
                self.assertTrue(found)
                self.assertTrue(all("contains logic" in item for item in found), found)

    def test_logic_in_the_files_that_bootstrap_calls_is_detected(self):
        for code in (
            "def premium(base, rate):\n    return base * rate",
            "def premium(base):\n    if base > limit:\n        return base",
            "def kind(user):\n    if user.role == 'admin':\n        return user",
            "def names(items):\n    return [item.name for item in items]",
            "def total(items):\n    return sum(items)",
            "def ready(app):\n    return app.started and app.healthy",
            "def wait(app):\n    while app.busy:\n        app.step()",
            "def start(app):\n    try:\n        app.start()\n    except OSError:\n        app.stop()",
            "def discount(price):\n    return price.minus(10)",
            "class Module:\n    def label(self, name):\n        return f'{name}'",
        ):
            for name in ("modules/rag/module.py", "main.py"):
                with self.subTest(name=name, code=code):
                    found = self.check(name, code)
                    self.assertTrue(found)
                    self.assertTrue(all("contains logic" in item for item in found), found)

    def test_wiring_in_a_module_file_is_accepted(self):
        code = (
            "from fastapi import APIRouter\n"
            "class Module:\n    def __init__(self):\n        self.value: str | None = None\n"
            "    def open(self) -> dict[str, int]:\n        if self.value is None:\n            raise RuntimeError('closed')\n"
            "        return self.value\n"
            "    def create_router(self) -> APIRouter:\n        router = APIRouter()\n"
            "        for item in (self.first, self.second):\n            router.include_router(item.router())\n        return router\n"
        )
        self.assertEqual(self.check("modules/rag/module.py", code), [])

    def test_wiring_in_bootstrap_is_accepted(self):
        code = (
            '"""Connects the modules."""\nfrom contextlib import asynccontextmanager\nfrom fastapi import FastAPI\n'
            "from App.modules.users import module as users\n"
            "def create_app() -> FastAPI:\n    @asynccontextmanager\n    async def lifespan(app):\n"
            "        users.check_configuration()\n        async with users.lifespan():\n            yield\n"
            "    app = FastAPI(title='x', lifespan=lifespan)\n    app.state.users = users\n"
            "    app.include_router(users.create_router())\n    return app\n"
        )
        self.assertEqual(self.check("bootstrap.py", code), [])


class PortContractTests(unittest.TestCase):
    def test_every_port_names_its_implementation(self):
        files = {".".join(path.relative_to(APP.parent).with_suffix("").parts) for path in (APP / "modules").glob("*/application/ports.py")}
        self.assertEqual(files, set(PORTS))
        for name, implementations in PORTS.items():
            module = import_module(name)
            ports = {key for key, value in vars(module).items()
                     if (isinstance(value, type) and is_protocol(value) and value.__module__ == name)
                     or (get_origin(value) is Callable and key[0] != "_")}
            with self.subTest(name=name):
                self.assertEqual(ports, set(implementations))

    def test_implementations_match_their_ports(self):
        for module, implementations in PORTS.items():
            for name, location in implementations.items():
                if location is None:
                    continue
                with self.subTest(port=name):
                    self.assertEqual(contract_problems(getattr(import_module(module), name), load(location)), [])

    def test_mismatches_are_detected(self):
        class Port(Protocol):
            @property
            def size(self) -> int: ...

            def get(self, key: str, *, limit: int = 1) -> bytes | None: ...

        class Good:
            def __init__(self):
                self.size = 0

            def get(self, key: str, *, limit: int | None = None, extra: bool = False) -> bytes: ...

        class WithoutData:
            def get(self, key: str, *, limit: int = 1) -> bytes | None: ...

        class Renamed(Good):
            get = None

            def fetch(self, key: str, *, limit: int = 1) -> bytes | None: ...

        class DroppedArgument(Good):
            def get(self, key: str) -> bytes | None: ...

        class RenamedArgument(Good):
            def get(self, name: str, *, limit: int = 1) -> bytes | None: ...

        class RequiredArgument(Good):
            def get(self, key: str, *, limit: int) -> bytes | None: ...

        class ExtraArgument(Good):
            def get(self, key: str, owner: str, *, limit: int = 1) -> bytes | None: ...

        class WrongArgumentType(Good):
            def get(self, key: int, *, limit: int = 1) -> bytes | None: ...

        class WrongResult(Good):
            def get(self, key: str, *, limit: int = 1) -> str | None: ...

        class MethodForData(WithoutData):
            def size(self) -> int: ...

        self.assertEqual(contract_problems(Port, Good), [])
        for implementation in (WithoutData, Renamed, DroppedArgument, RenamedArgument, RequiredArgument, ExtraArgument,
                               WrongArgumentType, WrongResult, MethodForData):
            with self.subTest(implementation=implementation.__name__):
                self.assertTrue(contract_problems(Port, implementation))

    def test_mismatched_functions_and_modules_are_detected(self):
        class Reporter(Protocol):
            def __call__(self, exc: Exception, *, fallback: str = "") -> str: ...

        def good(exc: Exception, *, fallback: str = "", log: bool = True) -> str: ...
        def without_fallback(exc: Exception) -> str: ...
        def optional() -> int | None: ...
        def without_reporter() -> Reporter | None: ...

        module = ModuleType("adapter")
        self.assertEqual(contract_problems(Reporter, good), [])
        self.assertTrue(contract_problems(Reporter, without_fallback))
        self.assertTrue(contract_problems(Reporter, module))
        self.assertEqual(contract_problems(Callable[[Exception], str], good), [])
        self.assertTrue(contract_problems(Callable[[], str], good))
        self.assertTrue(contract_problems(Callable[[], int], optional))
        self.assertTrue(contract_problems(Callable[[], Reporter], without_reporter))


if __name__ == "__main__":
    unittest.main()
