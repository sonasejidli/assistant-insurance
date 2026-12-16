import unittest
from unittest.mock import Mock

from pydantic import ValidationError

from App.modules.premiums.presentation.routes import PremiumRoutes
from App.modules.premiums.presentation.schemas import Calculation


class CalculatePremiumTests(unittest.TestCase):
    def test_arithmetic_has_no_claim_of_legal_applicability(self):
        disclaimer = Mock(return_value="Notice")
        result = PremiumRoutes(disclaimer).calculate_premium(Calculation(base_azn="11000", rate_percent="1", language="az"))
        self.assertEqual(result["amount_azn"], "110.00")
        self.assertIn("not verified", result["warning"])
        self.assertEqual(result["disclaimer"], "Notice")
        disclaimer.assert_called_once_with("az")
        with self.assertRaises(ValidationError):
            Calculation(base_azn="NaN", rate_percent="1")
