"""The prepare_index command: it switches and deletes only when it should."""

from contextlib import redirect_stderr, redirect_stdout
import io
import unittest
from unittest.mock import patch

from App.modules.rag import prepare_index
from App.modules.rag.infrastructure.retrieval import qdrant_collections, qdrant_index, text_retriever


class PrepareIndexTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(qdrant_index, QDRANT_MODE="server", QDRANT_URL="http://qdrant:6333", QDRANT_PATH=""))
        self.client = self.enterContext(patch.object(qdrant_index, "connect")).return_value
        self.retriever = self.enterContext(patch.object(text_retriever, "TextRetriever"))
        self.activate = self.enterContext(patch.object(qdrant_collections, "activate"))
        self.enterContext(patch.object(qdrant_collections, "overview", return_value=[
            {"name": "insurance_chunks_a", "role": "active", "points": 3}, {"name": "insurance_chunks_b", "role": "old", "points": 2}]))
        self.delete = self.enterContext(patch.object(qdrant_collections, "delete_old", return_value=["insurance_chunks_b"]))

    def run_command(self, *arguments):
        output = io.StringIO()
        with patch("sys.argv", ["prepare_index", *arguments]), redirect_stdout(output), redirect_stderr(io.StringIO()):
            prepare_index.main()
        return output.getvalue()

    def test_complete_index_is_built_then_activated_and_nothing_is_deleted(self):
        self.run_command()
        self.retriever.assert_called_once()
        self.assertIs(self.retriever.call_args.kwargs["build_index"], True)
        index = self.retriever.return_value.vector_index
        self.activate.assert_called_once_with(index.client, index.collection)
        self.delete.assert_not_called()

    def test_failed_build_does_not_switch(self):
        self.retriever.side_effect = RuntimeError("interrupted")
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            self.run_command()
        self.activate.assert_not_called()

    def test_cleanup_lists_by_default_and_deletes_only_when_told(self):
        output = self.run_command("--cleanup")
        self.assertIn("old             2 points  insurance_chunks_b", output)
        self.delete.assert_not_called()
        self.assertIn("Deleted: insurance_chunks_b", self.run_command("--cleanup", "--delete"))
        self.delete.assert_called_once_with(self.client)
        self.retriever.assert_not_called()
        self.activate.assert_not_called()

    def test_unclear_commands_and_settings_are_refused(self):
        for arguments in (["--delete"], ["--manifest", "--cleanup"]):
            with self.subTest(arguments=arguments), self.assertRaises(SystemExit):
                self.run_command(*arguments)
        for settings in ({"QDRANT_MODE": "", "QDRANT_URL": ""}, {"QDRANT_MODE": "memory", "QDRANT_URL": "", "APP_ENV": "test"},
                         {"QDRANT_MODE": "local", "QDRANT_URL": "", "QDRANT_PATH": "relative"}):
            with self.subTest(settings=settings), patch.multiple(qdrant_index, **settings), self.assertRaises(SystemExit):
                self.run_command()
        self.retriever.assert_not_called()


if __name__ == "__main__":
    unittest.main()
