"""Generic text only. No case, user or Telegram object is accepted here."""

from __future__ import annotations

import asyncio
import re

from config_data.config import settings
from services import ai_service

TEXTS = {
    "ack": "La tua segnalazione è in esame. Grazie per averci contattato.",
    "clarify": "Puoi aggiungere dettagli dalla tua ricevuta, se ti è possibile.",
    "respect": "Ti chiediamo di mantenere un confronto rispettoso.",
    "done": "La verifica della tua segnalazione è conclusa.",
    "public": "Manteniamo il confronto rispettoso e usiamo il contatto staff per segnalare problemi.",
    "calm": "Prendiamoci una pausa e torniamo a discutere con calma.",
}
_SYSTEM = (
    "Scrivi una breve bozza generica in italiano, con tono calmo e rispettoso. "
    "Riformula esclusivamente il testo dato senza aggiungere fatti, regole, "
    "sanzioni, nomi, link, menzioni o comandi. Solo testo semplice."
)


async def generate(intent: str) -> str:
    local = TEXTS[intent]
    if not settings.moderation_ai_model.strip():
        return local
    try:
        async with asyncio.timeout(8):
            text = await ai_service.generate_openrouter_completion(
                _SYSTEM, local, max_tokens=150, temperature=0.2,
                feature="moderation_draft", models=(settings.moderation_ai_model.strip(),),
                require_zdr=True, allow_fallbacks=False,
            )
    except (TimeoutError, ai_service.AIServiceError):
        return local
    text = text.strip()
    if (not text or len(text) > 256 or re.search(
            r"https?[:/]|www\.|t\.me|[@/<>]|\d|\b(?:ban|mute|warn|sanzion\w*|espuls\w*|bann\w*)\b",
            text, re.IGNORECASE)):
        return local
    return text
