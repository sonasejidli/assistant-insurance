"""Replies used when an answer cannot be delivered."""

from typing import Literal


DeliveryFailure = Literal["verification_failed", "provider_rate_limit", "provider_timeout",
                          "provider_unavailable", "internal_error"]
MESSAGES = {
    "verification_failed": {
        "az": "Cavabı etibarlı şəkildə yoxlamaq mümkün olmadı.",
        "en": "The answer could not be reliably verified.",
        "ru": "Не удалось надёжно проверить ответ.",
    },
    "provider_rate_limit": {
        "az": "Cavab xidməti müvəqqəti əlçatan deyil. Bir qədər sonra yenidən cəhd edin.",
        "en": "The answer service is temporarily unavailable. Please try again shortly.",
        "ru": "Сервис ответов временно недоступен. Повторите попытку чуть позже.",
    },
    "provider_timeout": {
        "az": "Cavab xidməti vaxtında cavab vermədi. Yenidən cəhd edin.",
        "en": "The answer service did not respond in time. Please try again.",
        "ru": "Сервис ответов не ответил вовремя. Повторите попытку.",
    },
    "provider_unavailable": {
        "az": "Cavab xidməti müvəqqəti işləmir. Bir qədər sonra yenidən cəhd edin.",
        "en": "The answer service is temporarily unavailable. Please try again shortly.",
        "ru": "Сервис ответов временно недоступен. Повторите попытку чуть позже.",
    },
    "internal_error": {
        "az": "Sorğunu emal etmək mümkün olmadı. Yenidən cəhd edin.",
        "en": "The request could not be processed. Please try again.",
        "ru": "Не удалось обработать запрос. Повторите попытку.",
    },
}


def answer_recovery(status: DeliveryFailure, language: str) -> dict:
    return {"answer": "", "delivery_status": status, "delivery_message": MESSAGES[status][language],
            "answer_mode": None, "sources": [], "references": [], "warnings": [],
            "limits": [], "previews": [], "related_articles": [], "language": language}
