"""Full history and deferred title verification keep existing financial fences."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock
from datetime import datetime, UTC

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters.command import CommandObject
from aiogram.methods import EditMessageText
from aiogram.types import Chat, Message
from sqlalchemy import select, update, func

from database.models import AIGameSession, AIGameTurn, TwentyQuestionsGame, User
from handlers import common
from handlers import twenty_questions as ui
from handlers.callbacks import TwentyQuestionsHistoryCb
from services import ai_game_service as game, ai_service
from services import group_registry
from services.ai_game_types import FinishReason
from services.twenty_questions_catalog import GameDossier


async def _running(session, monkeypatch, *, turns=8):
    monkeypatch.setattr(group_registry, "get_group_id", lambda: -1001)
    monkeypatch.setattr(game.settings, "twentyq_v2_enabled", True)
    monkeypatch.setattr(game, "has_configured_twenty_questions_provider", lambda: True)
    created = await game.create_twenty_questions(
        session, creator_tg_id=42, title="Gioco", duration_seconds=3600,
        expires_at=None, max_coins_per_participant=100,
        target=GameDossier("portal_2", "Portal 2", (), "Puzzle cooperativo con portali."),
    )
    await game.start(session, created.session_id, group_id=-1001)
    await game.move_anchor(session, created.session_id, 77)
    session.add_all([
        AIGameTurn(
            session_id=created.session_id, turn_no=n, user_tg_id=42, kind="question",
            input_text=f"Domanda <{n}>?", output_json='{"verdetto":"si"}' if n % 2 else '{"verdetto":"no"}',
        ) for n in range(1, turns + 1)
    ])
    await session.execute(update(AIGameSession).where(AIGameSession.id == created.session_id).values(
        next_turn_no=turns + 1,
    ).execution_options(synchronize_session=False))
    await session.commit()
    return created.session_id


def _dm(user_id=42, *, status="member"):
    bot = SimpleNamespace(
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status=status)),
        edit_message_text=AsyncMock(),
        me=AsyncMock(return_value=SimpleNamespace(username="testbot")),
    )
    return SimpleNamespace(
        chat=Chat(id=user_id, type="private"), bot=bot,
        from_user=SimpleNamespace(id=user_id), answer=AsyncMock(),
    )


def _callback(dm, source_markup, page, session_id, *, chat_id=None):
    button = TwentyQuestionsHistoryCb(session_id=session_id, page=page)
    callback = SimpleNamespace(
        message=Message(
            chat=Chat(id=chat_id or dm.chat.id, type="private"), message_id=100, date=datetime.now(UTC),
            reply_markup=source_markup,
        ),
        from_user=dm.from_user, bot=dm.bot, answer=AsyncMock(),
    )
    return callback, button


@pytest.mark.parametrize("turns", [0, 1, 6, 7, 13])
async def test_entry_and_first_page_boundaries(session, monkeypatch, turns):
    session_id = await _running(session, monkeypatch, turns=turns)
    dm = _dm()
    view = await game.get_game_view(session, session_id)
    await session.rollback()
    entry = await ui._history_entry(dm.bot, view)
    assert (entry is not None) == (turns > 6)
    if entry:
        assert entry.inline_keyboard[0][0].url.endswith(f"?start=tqh_{session_id}")
    await ui.open_game_history(dm, session, f"tqh_{session_id}")
    assert ("Non ci sono" in dm.answer.call_args.args[0]) == (turns == 0)
    assert (dm.answer.call_args.kwargs["reply_markup"] is not None) == (turns > 6)


async def test_read_only_start_does_not_leave_sound_quest_or_backfill_trophies(session, monkeypatch, user_factory):
    from handlers.guess import play

    await user_factory(42, onboarding_completed=True)
    session_id = await _running(session, monkeypatch)
    leave = AsyncMock()
    welcome = AsyncMock()
    monkeypatch.setattr(play, "leave_answering", leave)
    monkeypatch.setattr(common, "_ensure_welcome_trophy", welcome)
    dm = _dm()
    await common.cmd_start(dm, CommandObject(command="start", args=f"tqh_{session_id}"), object(), session)
    leave.assert_not_awaited()
    welcome.assert_not_awaited()
    assert "Domanda &lt;1&gt;" in dm.answer.call_args.args[0]
    assert not session.in_transaction()


async def test_two_readers_keep_their_pages_while_the_group_card_updates(session, monkeypatch):
    session_id = await _running(session, monkeypatch, turns=12)
    first, second = _dm(), _dm(43)
    for reader in (first, second):
        await ui.open_game_history(reader, session, f"tqh_{session_id}")
    second_cb, second_page = _callback(second, second.answer.call_args.kwargs["reply_markup"], 1, session_id)
    await ui.cb_private_game_history(second_cb, second_page, session)
    assert "2/2" in second.bot.edit_message_text.call_args.kwargs["text"]

    session.add(AIGameTurn(
        session_id=session_id, turn_no=13, user_tg_id=44, kind="question",
        input_text="Nuovo turno del gruppo", output_json='{"verdetto":"no"}',
    ))
    await session.commit()
    live = await game.get_game_view(session, session_id)
    group_bot = _dm().bot
    await ui.refresh_group_card(group_bot, session, live)
    group_edit = group_bot.edit_message_text.call_args.kwargs
    assert group_edit["chat_id"] == -1001 and group_edit["message_id"] == 77
    assert "Nuovo turno del gruppo" in group_edit["text"]
    assert group_edit["reply_markup"].inline_keyboard[0][0].url.endswith(f"?start=tqh_{session_id}")
    first.bot.edit_message_text.assert_not_awaited()
    second.bot.edit_message_text.assert_awaited_once()

    first_cb, first_page = _callback(first, first.answer.call_args.kwargs["reply_markup"], 1, session_id)
    await ui.cb_private_game_history(first_cb, first_page, session)
    assert "2/3" in first.bot.edit_message_text.call_args.kwargs["text"]
    assert first.bot.edit_message_text.call_args.kwargs["chat_id"] == 42
    group_bot.edit_message_text.assert_awaited_once()


async def test_legacy_history_button_redirects_without_editing_group_card(session, monkeypatch):
    session_id = await _running(session, monkeypatch)
    bot = SimpleNamespace(
        edit_message_text=AsyncMock(),
        me=AsyncMock(return_value=SimpleNamespace(username="testbot")),
    )
    callback = SimpleNamespace(
        message=SimpleNamespace(chat=SimpleNamespace(id=-1001), message_id=77),
        bot=bot, answer=AsyncMock(),
    )
    await ui.cb_game_history(callback, TwentyQuestionsHistoryCb(session_id=session_id, page=0), session)
    bot.edit_message_text.assert_not_awaited()
    callback.answer.assert_awaited_once_with(url=f"https://t.me/testbot?start=tqh_{session_id}")


@pytest.mark.parametrize("finished", [False, True, "victory"])
async def test_all_history_pages_survive_updates_and_terminal_result_without_repaying(
    session, monkeypatch, user_factory, finished,
):
    await user_factory(42)
    session_id = await _running(session, monkeypatch)
    if finished == "victory":
        won = await game.submit_guess(session, session_id=session_id, user_tg_id=42, answer="Portal2")
        assert won.correct
        await session.commit()
    elif finished:
        await game.terminalize(session, session_id=session_id, reason=FinishReason.admin_closed)
        await session.commit()
    before_xp = await session.scalar(select(User.xp).where(User.tg_id == 42))
    await session.commit()

    async def edit(**kw):
        assert not session.in_transaction()

    dm, other = _dm(), _dm(43)
    dm.bot.edit_message_text.side_effect = edit
    for reader in (dm, other):
        await ui.open_game_history(reader, session, f"tqh_{session_id}")
        assert "1/2" in reader.answer.call_args.args[0]
    for page, first, last in ((1, 7, 8), (0, 1, 6)):
        source = dm.answer.call_args.kwargs if page else dm.bot.edit_message_text.call_args.kwargs
        callback, data = _callback(dm, source["reply_markup"], page, session_id)
        await ui.cb_private_game_history(callback, data, session)
        edit_args = dm.bot.edit_message_text.call_args.kwargs
        assert edit_args["chat_id"] == 42
        text = edit_args["text"]
        assert f"Domanda &lt;{first}&gt;" in text and f"Domanda &lt;{last}&gt;" in text
        assert "SÌ" in text and "NO" in text
        assert f"{page + 1}/2" in text
        assert ("Portal 2" in text) is bool(finished)
    other.bot.edit_message_text.assert_not_awaited()
    assert await session.scalar(select(func.count()).select_from(AIGameTurn)) == (9 if finished == "victory" else 8)
    assert await session.scalar(select(User.xp).where(User.tg_id == 42)) == before_xp
    # Appending does not move or overwrite the six entries on the first page.
    if not finished:
        session.add(AIGameTurn(
            session_id=session_id, turn_no=9, user_tg_id=42, kind="question",
            input_text="Nuova domanda", output_json='{"verdetto":"no"}',
        ))
        await session.commit()
        page = await game.get_game_view(session, session_id, history_page=0)
        assert [t.turn_no for t in page.recent_turns] == list(range(1, 7))
        last_page = await game.get_game_view(session, session_id)
        assert [t.turn_no for t in last_page.recent_turns] == [7, 8, 9]


@pytest.mark.parametrize("target,group,anchor,page", [
    ("missing", -1001, 77, 0), ("game", -999, 77, 0),
    ("game", -1001, 88, 0), ("game", -1001, 77, -1), ("game", -1001, 77, 99),
    ("ready", -1001, 77, 0), ("legacy", -1001, 77, 0),
])
async def test_history_rejects_foreign_cards_and_invalid_pages(session, monkeypatch, target, group, anchor, page):
    session_id = await _running(session, monkeypatch)
    if target == "ready":
        await session.execute(update(AIGameSession).where(AIGameSession.id == session_id).values(status="ready"))
    elif target == "legacy":
        await session.execute(update(TwentyQuestionsGame).where(TwentyQuestionsGame.session_id == session_id).values(rules_version=1))
    await session.commit()
    callback = SimpleNamespace(
        message=SimpleNamespace(chat=SimpleNamespace(id=group), message_id=anchor),
        bot=SimpleNamespace(edit_message_text=AsyncMock()), answer=AsyncMock(),
    )
    await ui.cb_game_history(callback, TwentyQuestionsHistoryCb(
        session_id=-1 if target == "missing" else session_id, page=page,
    ), session)
    assert callback.answer.call_args.args == ("Storico non disponibile.",)
    callback.bot.edit_message_text.assert_not_awaited()


async def test_history_edit_failure_never_publishes_a_new_card(session, monkeypatch):
    session_id = await _running(session, monkeypatch)
    dm = _dm()
    await ui.open_game_history(dm, session, f"tqh_{session_id}")
    callback, data = _callback(dm, dm.answer.call_args.kwargs["reply_markup"], 1, session_id)
    dm.bot.edit_message_text.side_effect = TelegramBadRequest(
        method=EditMessageText(text="test"), message="message is not modified",
    )
    await ui.cb_private_game_history(callback, data, session)
    dm.answer.assert_awaited_once()
    assert (await game.get_game_view(session, session_id)).anchor_message_id == 77


@pytest.mark.parametrize("payload", ["tqh_", "tqh_0", "tqh_０１", "tqh_2147483648", "tqh_9999999999999999999999"])
async def test_reader_rejects_invalid_ids_without_membership_io(session, payload):
    dm = _dm()
    await ui.open_game_history(dm, session, payload)
    dm.answer.assert_awaited_once_with("Storico non disponibile.")
    dm.bot.get_chat_member.assert_not_awaited()


@pytest.mark.parametrize("failure", ["left", "network", "foreign", "forged", "missing_markup"])
async def test_reader_rechecks_access_and_callback_context(session, monkeypatch, failure):
    session_id = await _running(session, monkeypatch)
    dm = _dm()
    await ui.open_game_history(dm, session, f"tqh_{session_id}")
    assert "Domanda" in dm.answer.call_args.args[0]
    markup = dm.answer.call_args.kwargs["reply_markup"]
    if failure == "left":
        dm.bot.get_chat_member.return_value = SimpleNamespace(status="left")
    elif failure == "network":
        dm.bot.get_chat_member.side_effect = TimeoutError
    callback, data = _callback(
        dm, None if failure == "missing_markup" else markup,
        0 if failure == "forged" else 1, session_id, chat_id=43 if failure == "foreign" else None,
    )
    await ui.cb_private_game_history(callback, data, session)
    callback.answer.assert_awaited_once_with("Storico non disponibile.")
    dm.bot.edit_message_text.assert_not_awaited()
    if failure in {"left", "network"}:
        await ui.open_game_history(dm, session, f"tqh_{session_id}")
        assert dm.answer.call_args.args == ("Storico non disponibile.",)


@pytest.mark.parametrize("failure", [False, True])
async def test_guess_handler_commits_both_boundaries_and_refunds_provider_failure(
    session, monkeypatch, user_factory, failure,
):
    await user_factory(42)
    session_id = await _running(session, monkeypatch)
    # Seeded history is independent of the user's guess quota.
    async def classify(canonical, answer, *, dossier_json):
        assert not session.in_transaction()
        assert canonical == "Portal 2" and answer == "Portl 2"
        assert "cooperativo" in dossier_json
        if failure:
            raise ai_service.AIServiceError("unavailable")
        return "correct"

    monkeypatch.setattr(ui, "classify_title", classify)
    monkeypatch.setattr(ui, "publish_terminal", AsyncMock())
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=42), chat=SimpleNamespace(id=-1001), bot=object(),
        reply=AsyncMock(return_value=None),
    )
    await ui._play_v2_guess(message, session, session_id=session_id, answer="Portl 2")
    assert not session.in_transaction()
    quota = await game.get_personal_quota(session, session_id, 42)
    assert quota.guesses_used == (0 if failure else 1)
    assert ui.publish_terminal.await_count == (0 if failure else 1)
    if failure:
        assert "non è stato consumato" in message.reply.call_args.args[0]
