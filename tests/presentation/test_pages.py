import json
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from App.bootstrap import ask_use_case
from App.domain.answers import templates
from App.infrastructure.retrieval import text_retriever
from App.presentation import schemas
from App.presentation.routes import pages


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

    def test_arithmetic_has_no_claim_of_legal_applicability(self):
        result = pages.calculate_premium(schemas.Calculation(base_azn="11000", rate_percent="1"))
        self.assertEqual(result["amount_azn"], "110.00")
        self.assertIn("not verified", result["warning"])
        with self.assertRaises(ValidationError):
            schemas.Calculation(base_azn="NaN", rate_percent="1")
