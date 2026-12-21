"""Text gateway contract with mocked OpenRouter and budget ledger."""

from __future__ import annotations

import asyncio
from functools import partial
from unittest.mock import AsyncMock

import pytest
from aioresponses import aioresponses

from services import ai_budget, ai_service
from services.ai_service import AIServiceError

generate_completion = partial(
    ai_service.generate_openrouter_completion, feature="entertainment",
    models=("deepseek/deepseek-v4.1-flash-1214",), require_zdr=False,
)


@pytest.fixture
def with_api_key(monkeypatch):
    monkeypatch.setattr(ai_service.settings, "openrouter_api_key", "test-key")
    monkeypatch.setattr(ai_budget, "reserve", AsyncMock(return_value=ai_budget.Reservation("r", "2026-11", 1000)))
    monkeypatch.setattr(ai_budget, "settle", AsyncMock())


async def test_generate_completion_success(with_api_key):
    payload = {
        "choices": [{"message": {"content": "  Risposta dal modello.  "}}]
    }
    with aioresponses() as m:
        m.post(ai_service.settings.openrouter_url, status=200, payload=payload)
        result = await generate_completion("system prompt", "user text")

        assert result == "Risposta dal modello."

        # Verify the outgoing payload: system + user prompt, NO moderation fields.
        request = next(iter(m.requests.values()))[0]
        sent = request.kwargs["json"]
        assert sent["messages"] == [
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": "user text"},
        ]
        assert "moderation" not in sent
        assert all("moderat" not in key.lower() for key in sent)


async def test_default_temperature_in_payload(with_api_key):
    payload = {"choices": [{"message": {"content": "ok"}}]}
    with aioresponses() as m:
        m.post(ai_service.settings.openrouter_url, status=200, payload=payload)
        await generate_completion("sys", "user")
        sent = next(iter(m.requests.values()))[0].kwargs["json"]
        assert sent["temperature"] == ai_service._TEMPERATURE


async def test_custom_temperature_overrides_default(with_api_key):
    payload = {"choices": [{"message": {"content": "ok"}}]}
    with aioresponses() as m:
        m.post(ai_service.settings.openrouter_url, status=200, payload=payload)
        await generate_completion("sys", "user", temperature=0.5)
        sent = next(iter(m.requests.values()))[0].kwargs["json"]
        assert sent["temperature"] == 0.5


async def test_generate_completion_http_error(with_api_key):
    with aioresponses() as m:
        m.post(ai_service.settings.openrouter_url, status=500, body="boom")
        with pytest.raises(AIServiceError):
            await generate_completion("sys", "user")


async def test_generate_completion_timeout(with_api_key):
    with aioresponses() as m:
        m.post(ai_service.settings.openrouter_url, exception=asyncio.TimeoutError())
        with pytest.raises(AIServiceError):
            await generate_completion("sys", "user")


async def test_generate_completion_malformed_body(with_api_key):
    with aioresponses() as m:
        m.post(ai_service.settings.openrouter_url, status=200, payload={"unexpected": "shape"})
        with pytest.raises(AIServiceError):
            await generate_completion("sys", "user")


async def test_generate_completion_missing_key(monkeypatch):
    monkeypatch.setattr(ai_service.settings, "openrouter_api_key", "")
    # No aioresponses context → if a network call were attempted it would error
    # differently; AIServiceError here proves we bail out before any request.
    with pytest.raises(AIServiceError):
        await generate_completion("sys", "user")


async def test_a_closed_think_block_never_reaches_the_caller(with_api_key):
    payload = {"choices": [{"message": {
        "content": "<think>Valuto il tono richiesto.</think>La risposta vera."
    }}]}
    with aioresponses() as m:
        m.post(ai_service.settings.openrouter_url, status=200, payload=payload)

        assert await generate_completion("sys", "user") == "La risposta vera."


async def test_an_unterminated_think_block_is_stripped_too(with_api_key):
    """La forma pericolosa: `max_tokens` tronca il ragionamento PRIMA di `</think>`,
    quindi non c'è nessun tag di chiusura a cui appoggiarsi."""
    payload = {"choices": [{"message": {
        "content": "Ecco.\n<think>sto ancora ragionando e non ho finito"
    }}]}
    with aioresponses() as m:
        m.post(ai_service.settings.openrouter_url, status=200, payload=payload)

        assert await generate_completion("sys", "user") == "Ecco."


async def test_a_reply_that_is_only_reasoning_is_an_error_not_an_empty_message(
    with_api_key,
):
    """Meglio il messaggio di fallback che una risposta vuota in chat."""
    payload = {"choices": [{"message": {"content": "<think>solo pensieri</think>"}}]}
    with aioresponses() as m:
        m.post(ai_service.settings.openrouter_url, status=200, payload=payload)

        with pytest.raises(AIServiceError):
            await generate_completion("sys", "user")


async def test_invalid_json_is_a_provider_failure(with_api_key, monkeypatch):
    with aioresponses() as mocked:
        mocked.post(ai_service.settings.openrouter_url, status=200, body="{broken", content_type="application/json")
        with pytest.raises(AIServiceError, match="malformed OpenRouter response"):
            await generate_completion("sys", "user")


async def test_retired_model_error_keeps_http_status_for_breaker(with_api_key, monkeypatch):
    with aioresponses() as mocked:
        mocked.post(ai_service.settings.openrouter_url, status=404, body="unavailable")
        with pytest.raises(AIServiceError) as raised:
            await generate_completion("s", "u")
    assert raised.value.status == 404
