import json
import unittest
from unittest.mock import patch

from App.modules.rag.domain.answers import templates
from App.modules.rag.infrastructure.retrieval import text_retriever
from App.modules.rag.module import ask_use_case
from App.modules.rag.presentation.routes import pages


class PageTests(unittest.TestCase):
    def test_opening_has_one_immediate_welcome_without_model_or_timer(self):
        with patch.object(text_retriever, "TextRetriever") as retriever, patch.object(ask_use_case, "answer_question") as model:
            page = pages.home().body.decode("utf-8")
        retriever.assert_not_called()
        model.assert_not_called()
        opening = page.split('<p id="welcome" class="intro" lang="az">', 1)[1].split("</p>", 1)[0]
        self.assertEqual(opening, "Xoş gəlmisiniz. Mən Azərbaycan sığorta qanunvericiliyi üzrə "
                                  "intellektual axtarış köməkçisiyəm. Cavablarımı konkret qanun, maddə "
                                  "və bəndə istinadla təqdim edirəm.")
        self.assertEqual(page.count(opening), 1)
        self.assertNotIn("scheduleIdle", page)
        self.assertNotIn("data.follow_up_messages", page)
        embedded = page.split('id="bot-templates">', 1)[1].split("</script>", 1)[0]
        self.assertEqual(json.loads(embedded), templates.load_templates())
        self.assertNotIn(".pdf", opening.lower())
        self.assertNotIn("Total indexed documents", opening)
