"""Create or update the tables of this module, and import accounts from the former SQLite file."""

from contextlib import closing
from pathlib import Path
import sqlite3
from typing import LiteralString

from alembic import command
from alembic.config import Config
import psycopg
from sqlalchemy import create_engine, make_url


def upgrade(url: str) -> None:
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).with_name("migrations")).replace("%", "%%"))
    engine = create_engine(make_url(url).set(drivername="postgresql+psycopg"))
    try:
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
    finally:
        engine.dispose()


def import_sqlite(url: str, path: Path) -> dict[str, int]:
    """Copy accounts and sessions in one transaction. Rows that already exist are kept, so repeating this is safe."""
    copied = {}
    tables: tuple[tuple[LiteralString, LiteralString], ...] = (
        ("accounts", "email, salt, password_hash"), ("sessions", "token_hash, email, expires_at"))
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as source, psycopg.connect(url) as db:
        for table, columns in tables:
            copied[table] = sum(
                db.execute(f"INSERT INTO {table} ({columns}) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", row).rowcount
                for row in source.execute(f"SELECT {columns} FROM {table}")
            )
    return copied
