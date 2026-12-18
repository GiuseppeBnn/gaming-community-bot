from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from config_data.config import settings
from services import ai_service


@pytest.mark.asyncio
async def test_generic_draft_no_context(monkeypatch):
    from services import moderation_drafts

    monkeypatch.setattr(settings, "moderation_ai_model", "test/synthetic")
    gateway = AsyncMock(return_value="Grazie per la pazienza.")
    monkeypatch.setattr(ai_service, "generate_openrouter_completion", gateway)
    assert await moderation_drafts.generate("ack") == "Grazie per la pazienza."
    first = gateway.await_args
    assert await moderation_drafts.generate("ack") == "Grazie per la pazienza."
    assert first == gateway.await_args
    assert first.kwargs["allow_fallbacks"] is False
    assert first.kwargs["require_zdr"] is True
    assert first.kwargs["feature"] == "moderation_draft"
    gateway.return_value = "https://example.org"
    assert await moderation_drafts.generate("ack") == moderation_drafts.TEXTS["ack"]
    with pytest.raises(KeyError):
        await moderation_drafts.generate("SECRET")


@pytest.mark.asyncio
async def test_fallbacks_and_cancel(monkeypatch):
    import asyncio
    from services import moderation_drafts
    monkeypatch.setattr(settings, "moderation_ai_model", "")
    gateway = AsyncMock(side_effect=ai_service.AIServiceError("unavailable"))
    monkeypatch.setattr(ai_service, "generate_openrouter_completion", gateway)
    assert await moderation_drafts.generate("public") == moderation_drafts.TEXTS["public"]
    gateway.assert_not_awaited()
    monkeypatch.setattr(settings, "moderation_ai_model", "test/synthetic")
    assert await moderation_drafts.generate("public") == moderation_drafts.TEXTS["public"]
    gateway.side_effect = TimeoutError
    assert await moderation_drafts.generate("public") == moderation_drafts.TEXTS["public"]
    gateway.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await moderation_drafts.generate("public")
