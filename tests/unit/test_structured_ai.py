from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from services import ai_budget, structured_ai


@pytest.fixture
def structured_request() -> structured_ai.StructuredRequest:
    return structured_ai.StructuredRequest(
        operation="twentyq_question",
        system_prompt="system-secret",
        user_prompt='{"dossier":"private","question":"q","history":[]}',
        schema_name="twentyq_verdict",
        schema={
            "type": "object",
            "properties": {
                "verdetto": {"type": "string", "enum": ["si", "no", "forse"]},
            },
            "required": ["verdetto"],
            "additionalProperties": False,
        },
        prompt_version="v2",
        schema_version="v2",
        max_output_tokens=72,
        temperature=0.2,
        thinking_level="low",
    )


def test_provider_neutral_contracts_are_immutable_and_complete(structured_request):
    assert structured_request.operation == "twentyq_question"
    with pytest.raises(FrozenInstanceError):
        structured_request.operation = "changed"

    assert {kind.value for kind in structured_ai.StructuredAIErrorKind} == {
        "missing_key",
        "authentication",
        "configuration",
        "quota",
        "rate_limit",
        "timeout",
        "network",
        "server",
        "refusal",
        "empty_output",
        "malformed_json",
        "invalid_schema",
        "invalid_enum",
        "output_limit",
        "budget_exhausted",
        "budget_unavailable",
        "deadline",
        "providers_unavailable",
    }
    error = structured_ai.StructuredAIError(
        "slow down",
        kind=structured_ai.StructuredAIErrorKind.rate_limit,
        provider="openrouter",
        status=429,
        retry_after_seconds=9,
    )
    assert (error.kind, error.provider, error.status, error.retry_after_seconds) == (
        structured_ai.StructuredAIErrorKind.rate_limit,
        "openrouter",
        429,
        9,
    )


@pytest.mark.parametrize(
    ("budget_feature", "expected_feature"),
    [(None, "twentyq_question"), ("eval-twentyq-a1b2c3d4e5f6", "eval-twentyq-a1b2c3d4e5f6")],
)
async def test_openrouter_preserves_runtime_budget_feature_or_uses_eval_override(
    monkeypatch, structured_request, budget_feature, expected_feature,
):
    """Ignoring the override loses per-run attribution; changing the default breaks live games."""
    monkeypatch.setattr(structured_ai.settings, "openrouter_api_key", "test-key")
    captured: dict[str, object] = {}

    async def reserve(**kwargs):
        captured.update(kwargs)
        return ai_budget.Reservation("r" * 36, "2026-09", expected_feature, "twentyq", 10)

    async def post_json_once(**_kwargs):
        raise structured_ai.StructuredAIError(
            "offline", kind=structured_ai.StructuredAIErrorKind.network, provider="openrouter",
        )

    async def settle(*_args, **_kwargs):
        return None

    monkeypatch.setattr(ai_budget, "reserve", reserve)
    monkeypatch.setattr(structured_ai, "_post_json_once", post_json_once)
    monkeypatch.setattr(structured_ai, "_settle_openrouter_authoritatively", settle)

    with pytest.raises(structured_ai.StructuredAIError):
        await structured_ai.OpenRouterStructuredProvider(
            budget_feature=budget_feature,
        ).generate_json(structured_request)

    assert captured["feature"] == expected_feature
    assert captured["budget_lane"] == "twentyq"


@pytest.mark.parametrize("feature", ["", "x" * 33])
def test_openrouter_rejects_unattributable_budget_feature_overrides(feature):
    """Accepting an empty or truncated identifier would make paid eval cost silently disappear."""
    with pytest.raises(ValueError, match="budget_feature"):
        structured_ai.OpenRouterStructuredProvider(budget_feature=feature)


def test_retry_after_parses_seconds_dates_and_rejects_invalid_values():
    assert structured_ai._retry_after_seconds(None) is None
    assert structured_ai._retry_after_seconds({"Retry-After": 3}) is None
    assert structured_ai._retry_after_seconds({"Retry-After": "-1"}) is None
    assert structured_ai._retry_after_seconds({"Retry-After": "not-a-date"}) is None
    assert structured_ai._retry_after_seconds({
        "Retry-After": "Wed, 31 Dec 2099 23:59:59 GMT",
    }) > 0
    assert structured_ai._retry_after_seconds({
        "Retry-After": "31 Dec 2099 23:59:59",
    }) > 0


@pytest.mark.parametrize(
    ("value", "schema", "failure"),
    [
        ({}, {"type": "object"}, None),
        ([], {"type": "array"}, None),
        (True, {"type": "boolean"}, None),
        (1, {"type": "integer"}, None),
        (True, {"type": "integer"}, "invalid_schema"),
        (1.5, {"type": "number"}, None),
        (float("inf"), {"type": "number"}, "invalid_schema"),
        (None, {"type": "null"}, None),
        ("x", {"type": "unknown"}, "invalid_schema"),
        ("x", ["not", "a", "schema"], "invalid_schema"),
        ("x", {"type": ["string", "null"]}, None),
        ("x", {"type": [42]}, "invalid_schema"),
        ({}, {"type": "object", "properties": []}, "invalid_schema"),
        ({}, {"type": "object", "required": "key"}, "invalid_schema"),
        (
            {"items": [1, "bad"]},
            {
                "type": "object",
                "properties": {
                    "items": {"type": "array", "items": {"type": "integer"}},
                },
            },
            "invalid_schema",
        ),
    ],
)
def test_local_schema_validation_covers_supported_json_types(value, schema, failure):
    got = structured_ai._schema_failure(value, schema)
    assert (got.value if got is not None else None) == failure
