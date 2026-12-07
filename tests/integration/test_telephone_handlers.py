from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters.command import CommandObject
from aiogram.methods import EditMessageMedia, EditMessageText, SendPhoto
from aiogram.types import BufferedInputFile, Chat, Message as TelegramMessage, PhotoSize
import pytest
from sqlalchemy import select

from database.models import TelephoneVisit
from handlers import common, telephone as ui
from handlers.callbacks import TelephoneCb
from services import telephone_service as game

GROUP = -1001234


class Bot:
    def __init__(self):
        self.sent, self.edits = [], []
        self.member = "member"
        self.failure = None
        self.db = None

    def _network(self):
        assert self.db is None or not self.db.in_transaction(), "DB transaction held over Telegram"

    async def get_chat_member(self, *args, **kw):
        self._network()
        if self.failure == "member":
            raise RuntimeError("test")
        return SimpleNamespace(status=self.member, is_member=True)

    async def me(self):
        self._network()
        if self.failure == "username":
            raise RuntimeError("test")
        return SimpleNamespace(username="testbot")

    async def send_message(self, chat_id, text, **kw):
        self._network()
        if self.failure == "message":
            raise RuntimeError("test")
        self.sent.append((chat_id, text, kw))
        return SimpleNamespace(
            message_id=len(self.sent), photo=[SimpleNamespace(file_id=f"file-{len(self.sent)}")]
        )

    async def send_photo(self, chat_id, photo, **kw):
        self._network()
        if self.failure == "missing":
            raise TelegramBadRequest(method=SendPhoto(chat_id=chat_id, photo=photo), message="missing")
        if self.failure == "photo":
            raise RuntimeError("test")
        return await self.send_message(chat_id, kw.get("caption"), photo=photo, **kw)

    async def edit_message_text(self, **kw):
        self._network()
        self.edits.append(kw)
        if self.failure == "edit":
            raise TelegramBadRequest(method=EditMessageText(text="test"), message="no permission")
        if self.failure == "no-text":
            raise TelegramBadRequest(
                method=EditMessageText(text="test"), message="there is no text in the message to edit",
            )
        if self.failure == "same":
            raise TelegramBadRequest(
                method=EditMessageText(text="test"), message="message is not modified"
            )

    async def edit_message_media(self, **kw):
        self._network()
        self.edits.append(kw)
        uploaded = isinstance(kw["media"].media, BufferedInputFile)
        if (uploaded and self.failure == "upload") or self.failure in {"missing", "no-text"}:
            raise TelegramBadRequest(method=EditMessageMedia(media=kw["media"]), message="missing")
        return TelegramMessage(
            message_id=kw["message_id"], date=datetime.now(timezone.utc),
            chat=Chat(id=kw["chat_id"], type="private" if kw["chat_id"] > 0 else "supergroup"),
            photo=[PhotoSize(file_id="collage", file_unique_id="unique", width=1360, height=800)],
        )

    async def edit_message_caption(self, **kw):
        self._network()
        self.edits.append(kw)


class Message:
    def __init__(self, bot, user=10, text="", reply_id=None, chat_type="private"):
        self.bot = bot
        self.chat = SimpleNamespace(id=user if chat_type == "private" else GROUP, type=chat_type)
        self.from_user = SimpleNamespace(id=user, full_name=f"User <{user}>")
        self.text = text
        self.reply_to_message = SimpleNamespace(message_id=reply_id)
        self.message_id = 1

    async def answer(self, text, **kw):
        return await self.bot.send_message(self.chat.id, text, **kw)

    async def answer_photo(self, photo, **kw):
        return await self.bot.send_photo(self.chat.id, photo, **kw)

    async def edit_text(self, text, **kw):
        return await self.answer(text, **kw)


@pytest.fixture
def setup(monkeypatch, session):
    monkeypatch.setattr(game.settings, "telephone_enabled", True)
    monkeypatch.setattr(game.settings, "openrouter_api_key", "fake")
    monkeypatch.setattr(ui.group_registry, "get_group_id", lambda: GROUP)
    generator = AsyncMock(return_value=b"test-image")
    monkeypatch.setattr(ui.image_service, "generate", generator)
    monkeypatch.setattr(ui.telephone_comparison, "build", AsyncMock(return_value=b"test-collage"))
    bot = Bot()
    bot.db = session
    return (
        bot,
        SimpleNamespace(get_state=AsyncMock(return_value=None), clear=AsyncMock()),
        generator,
    )


async def running(session):
    game_id = await game.create(session, 1)
    assert await game.start(session, game_id, GROUP)
    await session.commit()
    return game_id


async def prompt_id(session, game_id, user):
    return await session.scalar(
        select(TelephoneVisit.prompt_message_id).where(
            TelephoneVisit.session_id == game_id, TelephoneVisit.user_tg_id == user
        )
    )


def reader_callback(bot, game_id, user, message_id, kb, step):
    data = TelephoneCb(action="read", game_id=game_id, stage=step)
    message = TelegramMessage(
        chat=Chat(id=user, type="private"), message_id=message_id,
        date=datetime.now(timezone.utc), reply_markup=kb,
    )
    return SimpleNamespace(
        message=message, bot=bot, from_user=SimpleNamespace(id=user),
        data=data.pack(), answer=AsyncMock(),
    ), data


async def test_complete_private_relay_and_independent_readers(session, setup):
    bot, state, generator = setup
    game_id = await running(session)
    for user in range(10, 14):
        await ui.join(Message(bot, user), state, session, game_id)
        prompt = await prompt_id(session, game_id, user)
        await ui.reply(Message(bot, user, f"scene {user}", prompt), session)
        assert generator.call_args.args == (f"scene {user}",)
    view = await game.get_view(session, game_id)
    assert view.status == "finished" and view.anchor is not None
    assert generator.await_count == 4
    assert sum(chat == GROUP for chat, _, _ in bot.sent) == 2  # one card + one final notification
    assert "media" in bot.edits[-1]
    assert "scene 10" in bot.edits[-1]["media"].caption
    assert isinstance(bot.edits[-1]["media"].media, BufferedInputFile)
    assert view.comparison_file_id == "collage"
    button = bot.edits[-1]["reply_markup"].inline_keyboard[0][0]
    assert button.text == "🔎 Com’è successo?"
    assert button.url == f"https://t.me/testbot?start=telr_{game_id}"
    # Every author still receives their generated picture in private.
    assert sum("photo" in kw for _, _, kw in bot.sent) == 7  # 4 results + 3 incoming clues
    group_edits = len(bot.edits)
    for user, step in ((30, 2), (31, 4)):
        await ui.open_reveal(Message(bot, user), session, f"telr_{game_id}")
        chat_id, caption, opts = bot.sent[-1]
        assert chat_id == user and opts["protect_content"]
        assert "Passaggio 1/4" in caption and "User &lt;10&gt;" in caption
        assert opts["photo"] == view.stages[0].file_id
        cb, data = reader_callback(
            bot, game_id, user, len(bot.sent), opts["reply_markup"], step,
        )
        await ui.browse_reveal(cb, data, session)
        cb.answer.assert_awaited_once_with()
        assert bot.edits[-1]["media"].media == view.stages[step - 1].file_id
        assert f"Passaggio {step}/4" in bot.edits[-1]["media"].caption
    assert [edit["chat_id"] for edit in bot.edits[group_edits:]] == [30, 31]
    assert generator.await_count == 4
    ui.telephone_comparison.build.assert_awaited_once_with(
        bot, view.stages[0].file_id, view.stages[-1].file_id,
    )
    await ui.publish_card(bot, session, game_id)  # fresh view, as after restart
    assert bot.edits[-1]["media"].media == "collage"
    assert ui.telephone_comparison.build.await_count == 1
    assert sum(chat == GROUP for chat, _, _ in bot.sent) == 2


async def test_creation_is_admin_entry_and_disabled_mode_is_silent(session, setup, monkeypatch):
    bot, state, _ = setup
    cb = SimpleNamespace(
        message=Message(bot, 1), from_user=SimpleNamespace(id=1), answer=AsyncMock()
    )
    await ui.create(cb, state, session)
    assert len(await game.list_games(session)) == 1
    sent_count = len(bot.sent)
    monkeypatch.setattr(game.settings, "telephone_enabled", False)
    await ui.start_creation(Message(bot, 1), state, 1, session)
    assert len(bot.sent) == sent_count
    assert len(await game.list_games(session)) == 1


@pytest.mark.parametrize(
    "status,expected",
    [
        ("member", True),
        ("administrator", True),
        ("creator", True),
        ("restricted", True),
        ("left", False),
    ],
)
async def test_membership_is_fail_closed(setup, monkeypatch, status, expected):
    bot, _, _ = setup
    bot.member = status
    assert await ui._member(bot, 10) is expected
    bot.failure = "member"
    assert not await ui._member(bot, 10)
    monkeypatch.setattr(ui.group_registry, "get_group_id", lambda: 0)
    assert not await ui._member(bot, 10)


async def test_join_does_not_hijack_other_flows_and_never_sends_to_outsiders(session, setup):
    bot, state, generator = setup
    game_id = await running(session)
    await ui.join(Message(bot, chat_type="group"), state, session, game_id)
    assert not bot.sent
    state.get_state.return_value = "other-flow"
    await ui.join(Message(bot), state, session, game_id)
    assert "altra operazione" in bot.sent[-1][1]
    state.get_state.return_value = None
    bot.member = "left"
    await ui.join(Message(bot), state, session, game_id)
    assert "verificare" in bot.sent[-1][1]
    generator.assert_not_awaited()


async def test_double_join_resumes_without_extending_or_delivering_twice(session, setup):
    bot, state, _ = setup
    game_id = await running(session)
    await ui.join(Message(bot), state, session, game_id)
    before = await game.get_view(session, game_id)
    await ui.join(Message(bot), state, session, game_id)
    after = await game.get_view(session, game_id)
    assert before.token == after.token and before.since == after.since
    assert "tempo non riparte" in bot.sent[-1][1]


async def test_invalid_late_duplicate_and_unknown_replies_never_generate(session, setup):
    bot, state, generator = setup
    with pytest.raises(SkipHandler):
        await ui.reply(Message(bot, reply_id=999), session)
    game_id = await running(session)
    await ui.join(Message(bot), state, session, game_id)
    prompt = await prompt_id(session, game_id, 10)
    await ui.reply(Message(bot, text="x" * 151, reply_id=prompt), session)
    assert "150 caratteri" in bot.sent[-1][1]
    bot.member = "left"
    await ui.reply(Message(bot, text="scene", reply_id=prompt), session)
    assert "nessuna immagine" in bot.sent[-1][1]
    bot.member = "member"
    await game.finish(session, game_id, "admin_closed")
    await session.commit()
    await ui.reply(Message(bot, text="scene", reply_id=prompt), session)
    assert "nessuna nuova immagine" in bot.sent[-1][1]
    generator.assert_not_awaited()


@pytest.mark.parametrize("failure", ["provider", "photo"])
async def test_failed_paid_generation_closes_instead_of_retrying(session, setup, failure):
    bot, state, generator = setup
    game_id = await running(session)
    await ui.join(Message(bot), state, session, game_id)
    prompt = await prompt_id(session, game_id, 10)
    if failure == "provider":
        generator.side_effect = RuntimeError("safe test error")
    else:
        bot.failure = "photo"
    await ui.reply(Message(bot, text="scene", reply_id=prompt), session)
    assert (await game.get_view(session, game_id)).reason == "image_error"
    assert generator.await_count == 1
    assert any("senza ritentare" in text for _, text, _ in bot.sent)


async def test_delivery_failure_releases_only_claim_and_retains_seen_visit(session, setup):
    bot, state, _ = setup
    game_id = await running(session)
    c, _ = await game.claim(session, game_id, 99, "prev", GROUP)
    await game.delivered(session, c, 999)
    await game.begin_generation(session, c, "first")
    await game.complete(session, c, "previous-image")
    await session.commit()
    bot.failure = "photo"
    await ui.join(Message(bot), state, session, game_id)
    assert (await game.get_view(session, game_id)).token is None
    assert (await game.claim(session, game_id, 10, "again", GROUP))[1] == "seen"


async def test_delivery_expired_during_send_is_reported(session, setup, monkeypatch):
    bot, state, _ = setup
    game_id = await running(session)
    monkeypatch.setattr(game, "delivered", AsyncMock(return_value=False))
    await ui.join(Message(bot), state, session, game_id)
    assert any("durante la consegna" in t for _, t, _ in bot.sent)


async def test_publisher_noops_and_errors_are_bounded(session, setup):
    bot, _, _ = setup
    await ui.publish_card(bot, session, -1)
    ready = await game.create(session, 1)
    await session.commit()
    await ui.publish_card(bot, session, ready)
    assert not bot.sent
    game_id = await running(session)
    await ui.publish_card(bot, session, game_id)
    bot.failure = "same"
    await ui.publish_card(bot, session, game_id)
    bot.failure = "edit"
    with pytest.raises(TelegramBadRequest):
        await ui.publish_card(bot, session, game_id)
    await ui._refresh(bot, session, game_id)  # durable state is not rolled back
    bot.failure = None
    await game.finish(session, game_id, "admin_closed")
    await session.commit()
    await ui.publish_card(bot, session, game_id)
    assert "senza immagini" in bot.edits[-1]["text"]


async def finish_with_stages(session, game_id, stage_count):
    for number in range(1, stage_count + 1):
        c, _ = await game.claim(session, game_id, number + 10, "<user>", GROUP)
        await game.delivered(session, c, number)
        await game.begin_generation(session, c, '<a scene & "quote">')
        await game.complete(session, c, f"file-{number}")
    await game.finish(session, game_id, "image_error")
    await session.commit()


@pytest.mark.parametrize("stage_count", [1, 2, 3])
async def test_partial_reveal_recovers_when_initial_card_was_not_sent(session, setup, stage_count):
    bot, _, _ = setup
    game_id = await running(session)
    await finish_with_stages(session, game_id, stage_count)
    await ui.publish_card(bot, session, game_id)
    edit = bot.edits[-1]
    assert "catena raccolta" in edit["media"].caption
    assert "scena di partenza" in edit["media"].caption
    assert '&lt;a scene &amp; &quot;quote&quot;&gt;' in edit["media"].caption
    assert edit["reply_markup"].inline_keyboard[0][0].url.endswith(f"?start=telr_{game_id}")
    if stage_count == 1:
        assert edit["media"].media == "file-1"
        ui.telephone_comparison.build.assert_not_awaited()
    else:
        assert isinstance(edit["media"].media, BufferedInputFile)
        ui.telephone_comparison.build.assert_awaited_once_with(bot, "file-1", f"file-{stage_count}")
    assert (await game.get_view(session, game_id)).anchor is not None


@pytest.mark.parametrize("bad_anchor", [True, False])
async def test_comparison_rejects_foreign_anchor_and_running_game(session, setup, bad_anchor):
    bot, _, generator = setup
    game_id = await running(session)
    c, _ = await game.claim(session, game_id, 10, "user", GROUP)
    await game.delivered(session, c, 1)
    await game.begin_generation(session, c, "<a scene>")
    await game.complete(session, c, "file-1")
    if bad_anchor:
        await game.finish(session, game_id, "admin_closed")
    await session.commit()
    await ui.publish_card(bot, session, game_id)
    view = await game.get_view(session, game_id)
    callback = SimpleNamespace(
        message=SimpleNamespace(
            chat=SimpleNamespace(id=GROUP), message_id=view.anchor + (1 if bad_anchor else 0)
        ),
        bot=bot, answer=AsyncMock(),
    )
    before = len(bot.edits)
    await ui.gallery(callback, TelephoneCb(action="compare", game_id=game_id, stage=1), session)
    assert "non disponibile" in callback.answer.call_args.args[0]
    assert len(bot.edits) == before
    generator.assert_not_awaited()


@pytest.mark.parametrize("failure", ["download", "upload", "interrupted"])
async def test_collage_failure_or_restart_keeps_last_photo_without_recomposing(session, setup, failure):
    bot, _, generator = setup
    game_id = await running(session)
    await finish_with_stages(session, game_id, 2)
    if failure == "download":
        ui.telephone_comparison.build.side_effect = ValueError("unavailable")
    elif failure == "upload":
        bot.failure = "upload"
    else:
        # Snapshot after a crash between reserving the attempt and uploading its result.
        assert await game.claim_comparison(session, game_id)
        await session.commit()
    await ui.publish_card(bot, session, game_id)
    assert bot.edits[-1]["media"].media == "file-2"
    assert bot.edits[-1]["reply_markup"].inline_keyboard[0][0].url.endswith(f"?start=telr_{game_id}")
    assert (await game.get_view(session, game_id)).comparison_file_id == ""
    await ui.publish_card(bot, session, game_id)
    assert ui.telephone_comparison.build.await_count == (0 if failure == "interrupted" else 1)
    assert sum(chat == GROUP for chat, _, _ in bot.sent) == 2
    generator.assert_not_awaited()


@pytest.mark.parametrize("failure", ["missing", "no-text", "username"])
async def test_final_reader_remains_reachable_if_last_photo_or_identity_fails(session, setup, failure):
    bot, _, _ = setup
    game_id = await running(session)
    await finish_with_stages(session, game_id, 1)
    bot.failure = failure
    await ui.publish_card(bot, session, game_id)
    edit = bot.edits[-1]
    if failure == "username":
        assert edit["reply_markup"] is None
        assert f"/start telr_{game_id}" in edit["media"].caption
    else:
        assert "Ultima immagine non disponibile." in edit["text" if failure == "missing" else "caption"]
        assert edit["reply_markup"].inline_keyboard[0][0].url.endswith(f"?start=telr_{game_id}")


async def test_idempotent_edit_still_emits_one_pending_final_notification(session, setup):
    bot, _, _ = setup
    game_id = await running(session)
    await ui.publish_card(bot, session, game_id)
    await game.finish(session, game_id, "admin_closed")
    await session.commit()
    bot.failure = "same"
    await ui.publish_card(bot, session, game_id)
    await ui.publish_card(bot, session, game_id)
    assert sum(chat == GROUP for chat, _, _ in bot.sent) == 2
    assert (await game.get_view(session, game_id)).announced


@pytest.mark.parametrize("action,step,failure", [
    ("view", 1, None), ("compare", 2, None), ("compare", 1, "username"), ("view", 99, None),
])
async def test_legacy_gallery_never_edits_or_claims_a_pending_announcement(
    session, setup, monkeypatch, action, step, failure,
):
    bot, _, generator = setup
    game_id = await running(session)
    await ui.publish_card(bot, session, game_id)
    await finish_with_stages(session, game_id, 2)
    read_view = game.get_view
    read = AsyncMock(wraps=read_view)
    monkeypatch.setattr(game, "get_view", read)
    bot.failure = failure
    callback = SimpleNamespace(
        message=SimpleNamespace(chat=SimpleNamespace(id=GROUP), message_id=1),
        bot=bot, answer=AsyncMock(),
    )
    await ui.gallery(callback, TelephoneCb(action=action, game_id=game_id, stage=step), session)
    if step == 99:
        callback.answer.assert_awaited_once_with("Link non disponibile.")
        read.assert_not_awaited()
    else:
        read.assert_awaited_once_with(session, game_id)
        if failure:
            callback.answer.assert_awaited_once_with(f"In privato: /start telr_{game_id}", show_alert=True)
        else:
            callback.answer.assert_awaited_once_with(url=f"https://t.me/testbot?start=telr_{game_id}")
    assert not bot.edits
    assert len(bot.sent) == 1  # The original invite; claim/send belongs to the publisher.
    assert not (await read_view(session, game_id)).announced
    ui.telephone_comparison.build.assert_not_awaited()
    generator.assert_not_awaited()


async def test_reveal_link_preserves_active_sound_quest(session, setup, monkeypatch, user_factory):
    from handlers.guess import play

    bot, state, generator = setup
    await user_factory(10, onboarding_completed=True)
    game_id = await running(session)
    await finish_with_stages(session, game_id, 1)
    await ui.publish_card(bot, session, game_id)
    leave = AsyncMock()
    welcome = AsyncMock()
    monkeypatch.setattr(play, "leave_answering", leave)
    monkeypatch.setattr(common, "_ensure_welcome_trophy", welcome)
    await common.cmd_start(
        Message(bot), CommandObject(command="start", args=f"telr_{game_id}"), state, session,
    )
    leave.assert_not_awaited()
    welcome.assert_not_awaited()
    state.get_state.assert_not_awaited()
    assert bot.sent[-1][0] == 10 and bot.sent[-1][2]["photo"] == "file-1"
    assert bot.sent[-1][2]["reply_markup"] is None
    assert not session.in_transaction()
    generator.assert_not_awaited()


@pytest.mark.parametrize("reason", [
    "running", "other-group", "no-anchor", "outsider", "lookup-error", "invalid-id", "public",
])
async def test_reader_refuses_unpublished_or_unverified_access(session, setup, monkeypatch, reason):
    bot, _, _ = setup
    game_id = await running(session)
    if reason != "running":
        await finish_with_stages(session, game_id, 1)
    if reason != "no-anchor":
        await game.set_anchor(session, game_id, 100)
        await session.commit()
    if reason == "other-group":
        monkeypatch.setattr(ui.group_registry, "get_group_id", lambda: GROUP - 1)
    elif reason == "outsider":
        bot.member = "left"
    elif reason == "lookup-error":
        bot.failure = "member"
    payload = "telr_2147483648" if reason == "invalid-id" else f"telr_{game_id}"
    message = Message(bot, chat_type="group" if reason == "public" else "private")
    await ui.open_reveal(message, session, payload)
    assert [t for _, t, _ in bot.sent] == ([] if reason == "public" else ["Link non disponibile."])
    assert not session.in_transaction()


@pytest.mark.parametrize("failure", ["different-reader", "forged", "left", "missing", "same"])
async def test_private_navigation_stays_in_its_chat_on_bad_or_duplicate_tap(
    session, setup, monkeypatch, failure,
):
    bot, _, _ = setup
    game_id = await running(session)
    await finish_with_stages(session, game_id, 2)
    await game.set_anchor(session, game_id, 100)
    await session.commit()
    await ui.open_reveal(Message(bot), session, f"telr_{game_id}")
    kb = bot.sent[-1][2]["reply_markup"]
    callback, data = reader_callback(bot, game_id, 10, 1, kb, 2)
    if failure == "different-reader":
        callback.from_user.id = 42
    elif failure == "forged":
        callback.data = "tel:read:999:2"
    elif failure == "left":
        bot.member = "left"
    elif failure == "missing":
        bot.failure = "missing"
    else:
        edit = AsyncMock(side_effect=TelegramBadRequest(
            method=EditMessageMedia(media=ui._stage_photo(await game.get_view(session, game_id), 2)[0]),
            message="message is not modified",
        ))
        monkeypatch.setattr(bot, "edit_message_media", edit)
    await ui.browse_reveal(callback, data, session)
    assert len(bot.sent) == 1
    if failure == "same":
        assert edit.await_args.kwargs["chat_id"] == 10
        callback.answer.assert_awaited_once_with()
    elif failure == "missing":
        assert bot.edits[-1]["chat_id"] == 10
        assert callback.answer.await_args.kwargs["show_alert"]
    else:
        assert not bot.edits
        callback.answer.assert_awaited_once_with("Link non disponibile.")
    assert not session.in_transaction()
    ui.telephone_comparison.build.assert_not_awaited()


async def test_reader_start_missing_first_photo_retains_direct_access_to_second(session, setup):
    bot, _, _ = setup
    game_id = await running(session)
    await finish_with_stages(session, game_id, 2)
    await game.set_anchor(session, game_id, 100)
    await session.commit()
    bot.failure = "missing"
    await ui.open_reveal(Message(bot), session, f"telr_{game_id}")
    _, text, opts = bot.sent[-1]
    assert "Foto non disponibile." in text
    assert "&lt;a scene &amp; &quot;quote&quot;&gt;" in text
    assert "photo" not in opts and opts["protect_content"]
    bot.failure = None
    callback, data = reader_callback(bot, game_id, 10, 1, opts["reply_markup"], 2)
    await ui.browse_reveal(callback, data, session)
    assert bot.edits[-1]["media"].media == "file-2"


def retry_callback(bot, game_id, *, user=10, action="retry"):
    return SimpleNamespace(
        bot=bot, message=Message(bot, user), from_user=SimpleNamespace(id=user), answer=AsyncMock()
    ), TelephoneCb(action=action, game_id=game_id)


@pytest.mark.parametrize("fail_again", [False, True])
async def test_rejected_scene_gets_one_new_description_without_closing_the_relay(
    session, setup, fail_again,
):
    bot, state, generator = setup
    game_id = await running(session)
    await ui.join(Message(bot), state, session, game_id)
    prompt = await prompt_id(session, game_id, 10)
    rejection = ui.image_service.ImageError(
        "safe", kind="request_rejected", stage="generation", http_status=400,
    )
    generator.side_effect = rejection
    await ui.reply(Message(bot, text="first scene", reply_id=prompt), session)
    view = await game.get_view(session, game_id)
    assert view.status == "running" and view.kind == "writing" and view.attempts == 1
    assert any("scena diversa" in t for _, t, _ in bot.sent)
    cb, data = retry_callback(bot, game_id)
    await ui.retry_control(cb, data, state, session)
    await ui.reply(Message(bot, text=" first scene ", reply_id=prompt), session)
    assert generator.await_count == 1  # No repeat of the rejected payload.
    generator.side_effect = rejection if fail_again else None
    await ui.reply(Message(bot, text="different scene", reply_id=prompt), session)
    view = await game.get_view(session, game_id)
    assert generator.await_count == 2
    assert view.status == ("finished" if fail_again else "running")
    assert view.stage == (1 if fail_again else 2)
    await ui.reply(Message(bot, text="third scene", reply_id=prompt), session)
    assert generator.await_count == 2


async def test_transient_timeout_is_paused_and_one_manual_retry_can_succeed(session, setup):
    bot, state, generator = setup
    game_id = await running(session)
    await ui.join(Message(bot), state, session, game_id)
    prompt = await prompt_id(session, game_id, 10)
    generator.side_effect = ui.image_service.ImageError(
        "safe", kind="timeout", stage="generation", retryable=True
    )
    await ui.reply(Message(bot, text="scene", reply_id=prompt), session)
    view = await game.get_view(session, game_id)
    assert view.status == "running" and view.kind == "retry" and view.attempts == 1
    assert generator.await_count == 1
    assert any("staffetta è salva" in t for _, t, _ in bot.sent)
    await ui.join(Message(bot), state, session, game_id)
    assert bot.sent[-1][2]["reply_markup"] is not None
    wrong, data = retry_callback(bot, game_id, user=999)
    await ui.retry_control(wrong, data, state, session)
    assert generator.await_count == 1
    generator.side_effect = None
    cb, data = retry_callback(bot, game_id)
    await ui.retry_control(cb, data, state, session)
    assert generator.await_count == 2
    assert (await game.get_view(session, game_id)).stage == 2
    await ui.retry_control(cb, data, state, session)
    assert generator.await_count == 2


@pytest.mark.parametrize("action", ["retry", "leave"])
async def test_second_transient_failure_or_abandon_is_bounded(session, setup, action):
    bot, state, generator = setup
    game_id = await running(session)
    await ui.join(Message(bot), state, session, game_id)
    generator.side_effect = ui.image_service.ImageError(
        "safe", kind="http", http_status=503, retryable=True
    )
    await ui.reply(
        Message(bot, text="scene", reply_id=await prompt_id(session, game_id, 10)), session
    )
    cb, data = retry_callback(bot, game_id, action=action)
    await ui.retry_control(cb, data, state, session)
    view = await game.get_view(session, game_id)
    assert view.status == ("finished" if action == "retry" else "running")
    assert view.token is None
    assert generator.await_count == (2 if action == "retry" else 1)


async def test_retry_does_not_bypass_membership_or_other_fsm(session, setup):
    bot, state, generator = setup
    cb, data = retry_callback(bot, 999)
    state.get_state.return_value = "other"
    await ui.retry_control(cb, data, state, session)
    assert cb.answer.call_args.kwargs["show_alert"]
    state.get_state.return_value = None
    bot.member = "left"
    await ui.retry_control(cb, data, state, session)
    assert "Accesso" in cb.answer.call_args.args[0]
    generator.assert_not_awaited()


async def test_budget_failure_has_clear_message_and_no_retry_button(session, setup):
    bot, state, generator = setup
    game_id = await running(session)
    await ui.join(Message(bot), state, session, game_id)
    generator.side_effect = ui.ai_budget.AIBudgetExceeded("test")
    await ui.reply(
        Message(bot, text="scene", reply_id=await prompt_id(session, game_id, 10)), session
    )
    assert any("budget immagini" in t for _, t, _ in bot.sent)
    assert (await game.get_view(session, game_id)).status == "finished"
