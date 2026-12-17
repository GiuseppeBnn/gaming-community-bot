"""Exercise the dp.errors fallback with real aiogram Update envelopes."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from unittest.mock import AsyncMock
from types import SimpleNamespace

import pytest
from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    CallbackQuery,
    Chat,
    ErrorEvent,
    InaccessibleMessage,
    InlineQuery,
    Message,
    PollAnswer,
    Update,
    User,
)

from handlers import errors
from utils import alerts

_SENTINEL = "RISERVATO_TEST_123xyz"


def _user(user_id: int = 42) -> User:
    return User(id=user_id, is_bot=False, first_name="Tester", username="tester")


def _message(*, user=True, text: str | None = "/daily") -> Message:
    return Message(
        message_id=7,
        date=datetime.now(timezone.utc),
        chat=Chat(id=-100, type="supergroup"),
        from_user=_user() if user else None,
        text=text,
    )


def _callback(data: str = "quiz:start:7", message=None) -> CallbackQuery:
    return CallbackQuery(id="callback-7", from_user=_user(), chat_instance="test",
                         data=data, message=message)


def _event(exc: Exception, **payload) -> ErrorEvent:
    return ErrorEvent(update=Update(update_id=123, **payload), exception=exc)


@pytest.fixture(autouse=True)
def replies(monkeypatch):
    """No Telegram calls; keep Update/Message/CallbackQuery validation real."""
    message_reply = AsyncMock()
    callback_reply = AsyncMock()
    monkeypatch.setattr(Message, "answer", message_reply)
    monkeypatch.setattr(CallbackQuery, "answer", callback_reply)
    return message_reply, callback_reply


async def test_message_error_replies_to_user(replies, caplog):
    handled = await errors.on_error(_event(ValueError("boom"), message=_message()))
    assert handled is True
    replies[0].assert_awaited_once_with(errors._USER_MESSAGE)
    replies[1].assert_not_awaited()
    assert "update_type=message" in caplog.text
    assert "update_id=123" in caplog.text
    assert "ValueError" in caplog.text


async def test_callback_error_uses_alert(replies):
    handled = await errors.on_error(_event(KeyError("boom"), callback_query=_callback()))
    assert handled is True
    replies[1].assert_awaited_once_with(errors._USER_MESSAGE, show_alert=True)
    replies[0].assert_not_awaited()


@pytest.mark.parametrize("kind", ["message", "callback_query", "benign"])
async def test_sensitive_inputs_absent_from_logs_and_alert_dm(kind, caplog, monkeypatch):
    monkeypatch.setattr(alerts.settings, "admin_ids", [987])
    message = _message(text=_SENTINEL).model_copy(update={
        "from_user": User(id=456789, is_bot=False, first_name=_SENTINEL, username=_SENTINEL),
    })
    callback = _callback(data=_SENTINEL, message=message)
    exc = _bad_request(f"message is not modified {_SENTINEL}") if kind == "benign" else RuntimeError(_SENTINEL)
    payload = {"message": message} if kind == "message" else {"callback_query": callback}
    bot = SimpleNamespace(send_message=AsyncMock())
    alerts.reset()
    handler = alerts.TelegramAlertHandler(level=logging.DEBUG)
    logger = logging.getLogger(errors.__name__)
    logger.addHandler(handler)
    try:
        with caplog.at_level(logging.DEBUG, logger=errors.__name__):
            await errors.on_error(_event(exc, **payload))
        records = [r for r in caplog.records if r.name == errors.__name__]
        assert len(records) == 1 and records[0].exc_info is None
        formatted = alerts.format_alert(records[0])
        assert await alerts.drain(bot) == 1
        bot.send_message.assert_awaited_once_with(987, formatted, parse_mode=None)
        for output in (caplog.text, formatted):
            assert all(value not in output for value in (_SENTINEL, "456789", "chat_id", "username", "callback_data", "user_id"))
            assert "update_id=123" in output and type(exc).__name__ in output
    finally:
        logger.removeHandler(handler)
        alerts.reset()


async def test_survives_a_user_that_cannot_be_messaged(replies, caplog):
    replies[0].side_effect = RuntimeError("bot blocked by user")
    original = ValueError("original")
    assert await errors.on_error(_event(original, message=_message())) is True
    assert "Could not deliver" in caplog.text
    assert "ValueError" in caplog.text
    assert all(r.exc_info is None for r in caplog.records)


async def test_missing_user_and_message_does_not_crash(replies, caplog):
    assert await errors.on_error(_event(ValueError("boom"))) is True
    assert "update_type=unknown" in caplog.text
    replies[0].assert_not_awaited()
    replies[1].assert_not_awaited()


async def test_message_without_user_or_text(replies, caplog):
    assert await errors.on_error(
        _event(ValueError("boom"), message=_message(user=False, text=None)),
    ) is True
    assert "update_type=message" in caplog.text
    replies[0].assert_awaited_once_with(errors._USER_MESSAGE)


async def test_poll_vote_error_has_user_context_without_sending_a_message(replies, caplog):
    vote = PollAnswer(poll_id="poll-7", user=_user(), option_ids=[0],
                      option_persistent_ids=["option-0"])
    assert await errors.on_error(_event(ValueError("boom"), poll_answer=vote)) is True
    assert "update_type=poll_answer" in caplog.text
    replies[0].assert_not_awaited()
    replies[1].assert_not_awaited()


async def test_inline_error_does_not_invent_a_chat(replies, caplog):
    query = InlineQuery(id="inline-7", from_user=_user(), query="", offset="")
    assert await errors.on_error(_event(ValueError("boom"), inline_query=query)) is True
    assert "update_type=inline_query" in caplog.text
    replies[0].assert_not_awaited()
    replies[1].assert_not_awaited()


async def test_inaccessible_callback_message_is_safe(replies, caplog):
    message = InaccessibleMessage(message_id=7, chat=Chat(id=-100, type="supergroup"),
                                  date=0)
    assert await errors.on_error(
        _event(ValueError("boom"), callback_query=_callback(message=message)),
    ) is True
    assert "update_type=callback_query" in caplog.text
    replies[1].assert_awaited_once_with(errors._USER_MESSAGE, show_alert=True)


def _bad_request(text: str) -> TelegramBadRequest:
    from aiogram.methods import AnswerCallbackQuery

    return TelegramBadRequest(method=AnswerCallbackQuery(callback_query_id="callback-7"),
                              message=text)


@pytest.mark.parametrize("text", [
    "Bad Request: message is not modified",
    "Bad Request: query is too old and response timeout expired",
    "Bad Request: message to edit not found",
    "Bad Request: message can't be deleted",
])
async def test_benign_rejections_do_not_alert_the_user(text, replies, caplog):
    handled = await errors.on_error(_event(_bad_request(text), callback_query=_callback()))
    assert handled is True
    replies[1].assert_awaited_once_with()
    replies[0].assert_not_awaited()
    assert not any(r.levelno >= logging.WARNING for r in caplog.records)


async def test_benign_message_error_does_not_reply(replies):
    assert await errors.on_error(
        _event(_bad_request("Bad Request: message is not modified"), message=_message()),
    ) is True
    replies[0].assert_not_awaited()
    replies[1].assert_not_awaited()


async def test_benign_expired_callback_answer_failure_is_ignored(replies, caplog):
    replies[1].side_effect = _bad_request("Bad Request: query is too old")
    assert await errors.on_error(
        _event(_bad_request("Bad Request: query is too old"), callback_query=_callback()),
    ) is True
    assert not any(r.levelno >= logging.WARNING for r in caplog.records)


async def test_unexpected_bad_request_is_not_treated_as_benign(replies):
    await errors.on_error(_event(_bad_request("Bad Request: chat not found"),
                                 callback_query=_callback()))
    replies[1].assert_awaited_once_with(errors._USER_MESSAGE, show_alert=True)


@pytest.mark.parametrize("kind", ["message", "callback_query", "poll_answer"])
async def test_dispatcher_logs_exception_class_and_continues(kind, replies, caplog):
    """Reproduce production routing, not just a direct call with a fake Update."""
    dp = Dispatcher()
    original = ValueError("original handler failure")

    async def broken_handler(event):
        raise original

    dp.observers[kind].register(broken_handler)
    dp.errors.register(errors.on_error)
    payload = {
        "message": _message(),
        "callback_query": _callback(message=_message()),
        "poll_answer": PollAnswer(poll_id="poll-7", user=_user(), option_ids=[0],
                                  option_persistent_ids=["option-0"]),
    }
    async with Bot(token="1234567890:AAFtesttoken_ci") as bot:
        try:
            for update_id in (123, 124):
                assert await dp.feed_update(
                    bot, Update(update_id=update_id, **{kind: payload[kind]}),
                ) is True
        finally:
            await dp.storage.close()
    records = [r for r in caplog.records if r.name == errors.__name__]
    assert len(records) == 2
    assert all(r.exc_info is None for r in records)
    assert all(f"update_type={kind}" in r.getMessage() and "ValueError" in r.getMessage() for r in records)
    assert "original handler failure" not in caplog.text
    if kind == "message":
        assert replies[0].await_count == 2
    elif kind == "callback_query":
        assert replies[1].await_count == 2
    else:
        replies[0].assert_not_awaited()
        replies[1].assert_not_awaited()
