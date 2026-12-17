"""The deployment environment. Importing this module loads App/.env."""

import os
from pathlib import Path

from dotenv import load_dotenv


APP = Path(__file__).resolve().parents[2]
load_dotenv(APP / ".env")


def enabled(name: str) -> bool:
    return os.getenv(name, "").casefold() in {"1", "true", "yes"}
