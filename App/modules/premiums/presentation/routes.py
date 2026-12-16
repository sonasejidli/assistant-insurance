"""The premium calculator route."""

from collections.abc import Callable

from fastapi import APIRouter

from App.modules.premiums.application import calculate_premium as premium
from App.modules.premiums.presentation.schemas import Calculation


class PremiumRoutes:
    def __init__(self, disclaimer: Callable[[str], str]):
        self.disclaimer = disclaimer

    def calculate_premium(self, calculation: Calculation):
        return premium.calculate_premium(calculation.base_azn, calculation.rate_percent, calculation.language,
                                         disclaimer=self.disclaimer)

    def router(self) -> APIRouter:
        router = APIRouter()
        router.post("/calculate")(self.calculate_premium)
        return router
