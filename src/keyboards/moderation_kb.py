from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from config_data.config import settings
from handlers.callbacks import ModCaseCb, ReportCb


OUTCOME_TEXTS = {
    "confirmed": "Violazione confermata. Verifica conclusa.",
    "no_violation": "Nessuna violazione confermata.",
    "insufficient": "Elementi insufficienti.",
    "filter": "Filtro da rivedere.",
}


def report_button(text: str, action: str, ref: str = "") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=ReportCb(action=action, ref=ref).pack())


def case_button(text: str, action: str, ref: str = "", version: int = 0,
                arg: str = "") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=ModCaseCb(
        action=action, ref=ref, version=version, arg=arg
    ).pack())


def keyboard(*rows: list[InlineKeyboardButton], contact: bool = False) -> InlineKeyboardMarkup:
    buttons = list(rows)
    if contact and settings.moderation_contact_url:
        buttons.append([InlineKeyboardButton(text="Contatta una persona",
                           url=settings.moderation_contact_url)])
    return InlineKeyboardMarkup(inline_keyboard=buttons)
