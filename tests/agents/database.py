"""A migrated PostgreSQL schema for one test."""

import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql

from App.modules.agents import module as agents
from App.modules.users import module as users


class DatabaseCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        server, name = os.environ["DATABASE_TEST_URL"], f"test_{uuid4().hex}"
        with psycopg.connect(server, autocommit=True) as db:
            db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))

        def drop():
            with psycopg.connect(server, autocommit=True) as db:
                db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))
        self.addCleanup(drop)
        self.url = f"{server}{'&' if '?' in server else '?'}options=-csearch_path%3D{name}"
        self.enterContext(patch.dict(os.environ, {"DATABASE_URL": self.url}))
        users.upgrade_database()
        agents.upgrade_database()
