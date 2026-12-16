import unittest

from App.modules.rag.domain.legal import pdf_sections


class PdfSectionTests(unittest.TestCase):
    def test_pdf_section_page_matches_page_breaks_and_unique_legal_headings(self):
        self.assertEqual(pdf_sections.pdf_section_page(
            {"text": "A provision continues onto the next page."},
            ["A provision continues", "onto the next page."],
        ), 1)
        article = {"text": "Maddə 5 . Sığorta hadisələri fərqli sətirlərdədir", "metadata": {"article": "5"}}
        pages = ["M a d d ə 4. Başqa bölmə", "M a d d ə 5 . Sığorta hadisələri"]
        self.assertEqual(pdf_sections.pdf_section_page(article, pages), 2)
        self.assertIsNone(pdf_sections.pdf_section_page(article, [*pages, pages[-1]]))
