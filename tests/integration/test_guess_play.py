"""Playing a round in private — every guard between a message and a payout.

The order of the guards is the design, and each has a test that would go green
for the wrong reason if it moved:

    round exists → running → cooldown → already solved → deadline →
    attempts left → judge → record

The deadline check is stateless: `started_at + limit`, evaluated now. No asyncio
task, nothing to lose on a restart — and re-entering does not reset it, which is
the difference between a time limit and an infinite timer.

The judge is stubbed here on purpose. What is under test is the guard chain, not
the verdict logic; that lives in `test_guess_judge.py` and would only make these
tests slower and vaguer.
"""

from __future__ import annotations

import types
from datetime import timedelta

import pytest
from sqlalchemy import select

from database.models import GuessAttempt, GuessSession
from handlers.callbacks import GuessPlayCb
from handlers.guess import play as pl
from services import guess_judge, schedule_service
from services import guess_service as gs
from services.guess_judge import Verdict, normalize
from utils import cooldown


class _Bot:
    id = 999

    def __init__(self) -> None:
        self.media: list[tuple[int, str]] = []
        self.markup_cleared: list[int] = []
        self.actions: list[str] = []

    async def edit_message_reply_markup(self, chat_id=None, message_id=None, **kw):
        self.markup_cleared.append(message_id)

    async def send_chat_action(self, chat_id=None, action=None, **kw):
        self.actions.append(action)
        return True

    async def send_photo(self, chat_id, file_id, **kw):
        self.media.append((chat_id, file_id))

    async def send_audio(self, chat_id, file_id, **kw):
        self.media.append((chat_id, file_id))

    async def get_chat_administrators(self, chat_id):
        return []


class _Msg:
    _ids = iter(range(1000, 99999))

    def __init__(self, text: str | None = None, user_id: int = 7, bot=None) -> None:
        self.text = text
        self.bot = bot or _Bot()
        self.message_id = next(_Msg._ids)
        self.chat = types.SimpleNamespace(id=user_id, type="private")
        self.from_user = types.SimpleNamespace(id=user_id, full_name="Player")
        self.answers: list[str] = []
        self.markups: list = []

    async def answer(self, text, **kw):
        self.answers.append(text)
        self.markups.append(kw.get("reply_markup"))
        return _Msg(user_id=self.chat.id, bot=self.bot)

    async def reply(self, text, **kw):
        return await self.answer(text, **kw)

    @property
    def said(self) -> str:
        return "\n".join(self.answers)


@pytest.mark.parametrize("enabled", [False, True])
async def test_focus_legacy_link_never_sends_original(session, round_, monkeypatch, enabled):
    from unittest.mock import AsyncMock
    round_.focus_cell = 4
    round_.status = "running"
    await session.flush()
    monkeypatch.setattr(pl.settings, "fuori_campo_app", "fuoricampo" if enabled else "")
    m = _Msg()
    m.bot.get_me = AsyncMock(return_value=types.SimpleNamespace(username="testbot"))
    await pl.start_guess_session(m, session, AsyncMock(), round_.id)
    assert not m.bot.media
    assert not (await session.scalars(select(GuessSession))).all()
    if enabled:
        assert "?startapp=play_" in m.markups[0].inline_keyboard[0][0].url
    else:
        assert m.markups == [None] and "Fuori campo" not in m.said


class _FrozenUserMsg(_Msg):
    """A message whose `from_user` cannot be reassigned.

    aiogram's types are frozen pydantic models, so patching a player onto a
    bot-sent message raises at runtime. A plain stub would happily accept it and
    let that bug reach production green.
    """

    def __setattr__(self, name, value):
        if name == "from_user" and "from_user" in self.__dict__:
            raise TypeError("aiogram types are frozen: from_user is not assignable")
        super().__setattr__(name, value)


class _ResumeCb:
    """A callback whose `message` was sent by the bot — so `message.from_user` is
    the bot and only `callback.from_user` identifies the player."""

    def __init__(self, data: str, *, user_id: int = 7, bot_id: int = 999) -> None:
        self.data = data
        self.message = _FrozenUserMsg(user_id=user_id)
        # Construction, not reassignment — the same way pydantic builds a frozen
        # model. Every later write to `from_user` is what must raise.
        object.__setattr__(
            self.message, "from_user", types.SimpleNamespace(id=bot_id, full_name="Bot")
        )
        self.from_user = types.SimpleNamespace(id=user_id, full_name="Player")

    async def answer(self, *a, **kw):
        pass


@pytest.fixture
def state():
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage

    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=999, chat_id=7, user_id=7))


@pytest.fixture(autouse=True)
def _no_cooldown(monkeypatch):
    """Most tests here submit several answers in a row to reach a guard further
    down the chain, so the throttle is off by default and `TestCooldown` turns it
    back on explicitly. Leaving it on would make every one of them pass for the
    same uninteresting reason."""
    monkeypatch.setattr(pl.settings, "guess_answer_cooldown_seconds", 0)
    cooldown.reset()
    yield
    cooldown.reset()


@pytest.fixture
async def round_(session):
    r = await gs.create_round(
        session,
        kind="guess",
        creator_tg_id=1,
        title="Indovina",
        media_file_id="FILE",
        media_kind="photo",
        answer="Doom",
        aliases=[],
        hints=[(2, "Sparatutto")],
        max_attempts=3,
        time_limit_seconds=0,
        prize_first=100,
    )
    r.status = "running"
    await session.flush()
    return r


@pytest.fixture(autouse=True)
def judge(monkeypatch):
    """A local-only judge: exact match wins, everything else loses. No network,
    and no dependence on the verdict logic under test elsewhere.

    It counts its calls, because *not* being called is a property worth asserting:
    a message that a guard already rejected must never reach the model."""
    calls: list[str] = []

    async def _judge(session_, round__, raw):
        calls.append(raw)
        if normalize(raw) == normalize(round__.answer):
            return Verdict(correct=True, source="exact")
        return Verdict(correct=False, source="ai")

    monkeypatch.setattr(guess_judge, "judge", _judge)
    return calls


async def _playing(session, round_, state):
    await pl.start_guess_session(_Msg(), session, state, round_.id)


@pytest.mark.parametrize("kind,attempts", [("guess", 3), ("sound", 3), ("guess", 1)])
async def test_same_saga_feedback_counts_attempt_but_never_solves(
    session, round_, state, monkeypatch, kind, attempts,
):
    round_.kind = kind
    round_.max_attempts = attempts
    await session.flush()
    await _playing(session, round_, state)

    async def series(*args):
        return Verdict(correct=False, source="ai", same_series=True)

    monkeypatch.setattr(guess_judge, "judge", series)
    message = _Msg("Doom II")
    await pl.fsm_answer(message, session, state)
    assert "Saga corretta" in message.said
    assert "Indovinato!" not in message.said
    assert "Doom" not in message.said  # No solution or model text leaked.
    assert ("esauriti" in message.said) == (attempts == 1)
    assert await gs.attempts_left(session, round_, 7) == attempts - 1
    rows = (await session.execute(select(GuessAttempt))).scalars().all()
    assert len(rows) == 1 and rows[0].verdict == "series"
    sess = (await session.execute(select(GuessSession))).scalar_one()
    assert sess.solved_at is None
    rejected = await gs.recent_rejected(session, round_.id)
    assert rejected  # Admins can still inspect a misclassified series response.


@pytest.mark.parametrize("kind", ["guess", "sound"])
@pytest.mark.parametrize("closing", ["absolute", "duration"])
async def test_late_entry_saga_and_resume_respect_round_close_before_scheduler(
    session, round_, state, monkeypatch, user_factory, kind, closing,
):
    from unittest.mock import AsyncMock

    from aiogram.filters.command import CommandObject

    from handlers import common

    await user_factory(7, onboarding_completed=True)
    monkeypatch.setattr(common, "_ensure_welcome_trophy", AsyncMock())
    round_id = round_.id
    round_.kind = kind
    round_.media_kind = "audio" if kind == "sound" else "photo"
    started = gs.now()
    ends_at = started + timedelta(minutes=10)
    if closing == "absolute":
        round_.closes_at = ends_at
    else:
        round_.started_at = started
        round_.round_duration_seconds = 600
    round_.time_limit_seconds = 300
    await session.commit()
    clock = ends_at - timedelta(seconds=30)
    monkeypatch.setattr(gs, "now", lambda: clock)
    judged = []

    async def series(_, __, raw):
        judged.append(raw)
        return Verdict(correct=False, source="ai", same_series=True)

    monkeypatch.setattr(guess_judge, "judge", series)
    message = _Msg()
    await pl.start_guess_session(message, session, state, round_id)
    assert message.bot.media == [(7, "FILE")]
    first = await gs.get_session(session, round_id, 7)
    first_join = first.started_at
    verdict = _Msg("Doom II")
    await pl.fsm_answer(verdict, session, state)
    assert "Saga corretta" in verdict.said and "2</b> tentativi rimasti" in verdict.said
    await pl.cb_quit(_ResumeCb(""), state)
    # Opening another view must not touch the previous round or its attempts.
    help_view = _Msg()
    await common.cmd_start(help_view, CommandObject(command="start", args="help"), state, session)
    assert help_view.said
    resume = GuessPlayCb(action="resume", round_id=round_id)
    callback = _ResumeCb(resume.pack())
    clock = ends_at - timedelta(seconds=5)
    await pl.cb_resume(callback, session, state, resume)
    assert "2</b> tentativi rimasti" in callback.message.said
    assert (await gs.get_session(session, round_id, 7)).started_at == first_join

    clock = ends_at
    late = _Msg("Doom")
    await pl.fsm_answer(late, session, state)
    assert judged == ["Doom II"]
    assert await state.get_state() is None
    assert "Tempo scaduto" in late.said
    await state.set_state(pl.GuessPlayStates.answering)
    await state.set_data({"round_id": round_id + 1})  # An unrelated round now owns the DM.
    expired = _ResumeCb(resume.pack())
    await pl.cb_resume(expired, session, state, resume)
    assert "Tempo scaduto" in expired.message.said and not expired.message.bot.media
    assert (await state.get_data())["round_id"] == round_id + 1
    fresh = _Msg(user_id=8)
    await pl.start_guess_session(fresh, session, state, round_id)
    assert not fresh.bot.media and await gs.get_session(session, round_id, 8) is None
    current = await gs.get_round(session, round_id)
    assert current.status == "running"  # No manual close.
    assert await gs.attempts_left(session, current, 7) == 2
    assert f"{schedule_service.to_local(ends_at):%H:%M}" in message.said


@pytest.mark.parametrize("kind", ["guess", "sound"])
async def test_resuming_expired_session_does_not_reenter_answer_mode(
    session, round_, state, monkeypatch, kind,
):
    round_.kind = kind
    round_.time_limit_seconds = 60
    await session.flush()
    await _playing(session, round_, state)
    sess = await gs.get_session(session, round_.id, 7)
    started_at = sess.started_at
    monkeypatch.setattr(gs, "now", lambda: started_at + timedelta(seconds=60))
    message = _Msg()
    await pl.start_guess_session(message, session, state, round_.id)
    assert "Tempo scaduto" in message.said
    assert await state.get_state() is None
    assert not message.bot.media
    assert sess.started_at == started_at


async def test_navigation_clears_answer_mode_even_if_old_keyboard_cannot_be_edited(
    session, round_, state, monkeypatch,
):
    await _playing(session, round_, state)
    message = _Msg()

    async def unavailable(**kwargs):
        raise RuntimeError("old message deleted")

    monkeypatch.setattr(message.bot, "edit_message_reply_markup", unavailable)
    await pl.leave_answering(message, state)
    assert await state.get_state() is None


@pytest.mark.parametrize("destination", ["trivianerd_42", "quiz_42", "telefono_42", "sound_42"])
async def test_real_dispatcher_allows_new_game_link_during_old_answer_mode(
    session, round_, state, user_factory, monkeypatch, destination,
):
    from datetime import datetime, timezone
    from unittest.mock import AsyncMock
    from aiogram import Dispatcher, Router
    from aiogram.types import Chat, Message, Update, User
    from handlers import common, quiz, telephone

    await user_factory(7, onboarding_completed=True)
    await _playing(session, round_, state)
    await pl.fsm_answer(_Msg("Quake"), session, state)
    used = await gs.attempts_left(session, round_, 7)
    started = (await gs.get_session(session, round_.id, 7)).started_at
    monkeypatch.setattr(common, "_ensure_welcome_trophy", AsyncMock())
    reached = []

    async def enter(*args):
        assert await state.get_state() is None
        reached.append(args[-1])

    if destination.startswith(("trivianerd_", "quiz_")):
        monkeypatch.setattr(quiz, "start_quiz_session", enter)
    elif destination.startswith("telefono_"):
        monkeypatch.setattr(telephone, "join", enter)
    else:
        import handlers.guess
        monkeypatch.setattr(handlers.guess, "start_guess_session", enter)

    dispatcher = Dispatcher(storage=state.storage)
    first, last = Router(), Router()
    # Copy real registrations/filters: changing only fsm_answer's body cannot fix
    # aiogram's first-handler-wins behaviour, and this regression must catch it.
    for source, target, callback in [
        (pl.router.message, first.message, pl.fsm_answer),
        (common.router.message, last.message, common.cmd_start),
    ]:
        registered = next(h for h in source.handlers if h.callback is callback)
        target.register(callback, *(f.callback for f in registered.filters))
    dispatcher.include_routers(first, last)
    bot = _Bot()
    try:
        await dispatcher.feed_update(bot, Update(update_id=1, message=Message(
            message_id=90, date=datetime.now(timezone.utc),
            chat=Chat(id=7, type="private"),
            from_user=User(id=7, is_bot=False, first_name="Player"),
            text=f"/start {destination}",
        )), db_session=session, state=state, raw_state=pl.GuessPlayStates.answering.state)
    finally:
        await dispatcher.storage.close()
    assert reached == [42]
    assert await gs.attempts_left(session, round_, 7) == used
    assert (await gs.get_session(session, round_.id, 7)).started_at == started


async def _solved_at(session, uid: int = 7):
    return (
        await session.execute(select(GuessSession.solved_at).where(GuessSession.user_tg_id == uid))
    ).scalar_one()


class TestEntry:
    async def test_entering_sends_the_medium_and_arms_the_state(self, session, round_, state):
        m = _Msg()

        await pl.start_guess_session(m, session, state, round_.id)

        assert m.bot.media == [(7, "FILE")]
        assert await state.get_state() == pl.GuessPlayStates.answering.state
        assert (await state.get_data())["round_id"] == round_.id

    async def test_the_player_is_told_how_many_attempts_they_have(self, session, round_, state):
        m = _Msg()

        await pl.start_guess_session(m, session, state, round_.id)

        assert "3" in m.said

    async def test_the_description_is_shown_when_present(self, session, round_, state):
        round_.description = "Un classico sparatutto"
        await session.flush()
        m = _Msg()

        await pl.start_guess_session(m, session, state, round_.id)

        assert "Un classico sparatutto" in m.said

    async def test_a_time_limit_is_shown_as_a_wall_clock_deadline(self, session, round_, state):
        """Nobody should sit waiting for a "time's up!" that no timer will send."""
        round_.time_limit_seconds = 600
        await session.flush()
        m = _Msg()

        await pl.start_guess_session(m, session, state, round_.id)

        assert "fino alle" in m.said

    async def test_a_missing_round_says_so(self, session, state):
        m = _Msg()

        await pl.start_guess_session(m, session, state, 999)

        assert "non trovato" in m.said.lower() and await state.get_state() is None

    async def test_a_round_not_yet_started_says_so(self, session, round_, state):
        round_.status = "ready"
        await session.flush()
        m = _Msg()

        await pl.start_guess_session(m, session, state, round_.id)

        assert "non è ancora" in m.said and await state.get_state() is None

    async def test_a_finished_round_says_so(self, session, round_, state):
        round_.status = "finished"
        await session.flush()
        m = _Msg()

        await pl.start_guess_session(m, session, state, round_.id)

        assert "terminato" in m.said.lower() and await state.get_state() is None

    async def test_re_entering_does_not_reset_the_clock(self, session, round_, state):
        """Otherwise leaving and coming back is an infinite timer."""
        round_.time_limit_seconds = 600
        await session.flush()
        await pl.start_guess_session(_Msg(), session, state, round_.id)
        started = (await gs.get_session(session, round_.id, 7)).started_at

        await pl.start_guess_session(_Msg(), session, state, round_.id)

        assert (await gs.get_session(session, round_.id, 7)).started_at == started

    async def test_a_player_who_already_solved_it_is_told_so(self, session, round_, state):
        await _playing(session, round_, state)
        await pl.fsm_answer(_Msg("Doom"), session, state)
        m = _Msg()

        await pl.start_guess_session(m, session, state, round_.id)

        assert "già" in m.said and m.bot.media == [], "no need to resend the medium"

    async def test_a_player_out_of_attempts_cannot_re_enter(self, session, round_, state):
        await _playing(session, round_, state)
        for _ in range(3):
            await pl.fsm_answer(_Msg("Quake"), session, state)
        m = _Msg()

        await pl.start_guess_session(m, session, state, round_.id)

        assert "esaurito" in m.said.lower() and await state.get_state() is None

    async def test_a_medium_that_cannot_be_sent_does_not_arm_the_state(
        self, session, round_, state
    ):
        """Answering a round whose image never arrived would be guessing blind."""
        m = _Msg()

        async def _boom(*a, **kw):
            raise RuntimeError("wrong file identifier")

        m.bot.send_photo = _boom

        await pl.start_guess_session(m, session, state, round_.id)

        assert "admin" in m.said.lower()
        assert await state.get_state() is None


class TestAnswering:
    async def test_a_command_is_never_judged_or_counted(self, session, round_, state, judge):
        """/start (re-tapping «avvia» mid-round) must not reach the judge or cost an
        attempt — it is simply ignored while answering."""
        await _playing(session, round_, state)
        m = _Msg("/start guess_1")

        await pl.fsm_answer(m, session, state)

        assert judge == []  # the model was never called
        attempts = (await session.execute(
            select(GuessAttempt).where(GuessAttempt.round_id == round_.id)
        )).scalars().all()
        assert attempts == []
        assert m.said == ""  # ignored: no reply
        assert await state.get_state() == pl.GuessPlayStates.answering.state

    async def test_a_wrong_answer_is_told_how_many_are_left(self, session, round_, state):
        await _playing(session, round_, state)
        m = _Msg("Quake")

        await pl.fsm_answer(m, session, state)

        assert "2" in m.said

    async def test_a_right_answer_wins_and_clears_the_state(self, session, round_, state):
        await _playing(session, round_, state)
        m = _Msg("Doom")

        await pl.fsm_answer(m, session, state)

        assert await _solved_at(session) is not None
        assert await state.get_state() is None
        assert "indovinato" in m.said.lower()

    async def test_the_winning_attempt_count_is_reported(self, session, round_, state):
        await _playing(session, round_, state)
        await pl.fsm_answer(_Msg("Quake"), session, state)
        m = _Msg("Doom")

        await pl.fsm_answer(m, session, state)

        assert "2 tentativi" in m.said

    async def test_a_first_try_win_is_singular(self, session, round_, state):
        await _playing(session, round_, state)
        m = _Msg("Doom")

        await pl.fsm_answer(m, session, state)

        assert "1 tentativo" in m.said

    async def test_the_answer_is_persisted_even_when_wrong(self, session, round_, state):
        await _playing(session, round_, state)

        await pl.fsm_answer(_Msg("Quake"), session, state)

        rows = (
            (
                await session.execute(
                    select(GuessAttempt.raw_answer).where(GuessAttempt.round_id == round_.id)
                )
            )
            .scalars()
            .all()
        )
        assert rows == ["Quake"]

    async def test_a_hint_is_delivered_at_its_threshold(self, session, round_, state):
        await _playing(session, round_, state)
        await pl.fsm_answer(_Msg("Quake"), session, state)
        m = _Msg("Wolfenstein")

        await pl.fsm_answer(m, session, state)

        assert "Sparatutto" in m.said

    async def test_running_out_of_attempts_ends_the_session(self, session, round_, state):
        await _playing(session, round_, state)
        for _ in range(2):
            await pl.fsm_answer(_Msg("Quake"), session, state)
        m = _Msg("Quake")

        await pl.fsm_answer(m, session, state)

        assert "esauriti" in m.said.lower()
        assert await state.get_state() is None

    async def test_an_expired_deadline_refuses_the_answer(self, session, round_, state):
        round_.time_limit_seconds = 60
        await session.flush()
        await _playing(session, round_, state)
        sess = await gs.get_session(session, round_.id, 7)
        sess.started_at = sess.started_at - timedelta(seconds=120)
        await session.flush()
        m = _Msg("Doom")

        await pl.fsm_answer(m, session, state)

        assert "tempo" in m.said.lower()
        assert await _solved_at(session) is None, "a late correct answer must not win"

    async def test_a_round_closed_mid_play_stops_accepting(self, session, round_, state):
        await _playing(session, round_, state)
        round_.status = "finished"
        await session.flush()
        m = _Msg("Doom")

        await pl.fsm_answer(m, session, state)

        assert "chiuso" in m.said.lower()
        assert await state.get_state() is None

    async def test_an_unverified_verdict_says_so_and_does_not_charge(
        self, session, round_, state, monkeypatch
    ):
        await _playing(session, round_, state)

        async def _down(session_, round__, raw):
            return Verdict(correct=False, source="unavailable", verified=False)

        monkeypatch.setattr(guess_judge, "judge", _down)
        m = _Msg("qualcosa altro")

        await pl.fsm_answer(m, session, state)

        assert "verificare" in m.said.lower()
        assert await gs.attempts_left(session, round_, 7) == 3

    async def test_the_correct_answer_is_never_echoed_on_a_wrong_guess(
        self, session, round_, state
    ):
        """A player must not learn the answer from the rejection."""
        await _playing(session, round_, state)
        m = _Msg("Quake")

        await pl.fsm_answer(m, session, state)

        assert "Doom" not in m.said

    async def test_an_empty_message_is_not_an_attempt(self, session, round_, state):
        await _playing(session, round_, state)

        await pl.fsm_answer(_Msg(None), session, state)

        assert await gs.attempts_left(session, round_, 7) == 3

    async def test_a_stale_state_pointing_at_nothing_is_survived(self, session, round_, state):
        """FSM state has no TTL: a state left over from a deleted round must end
        the session, not raise."""
        await state.set_state(pl.GuessPlayStates.answering)
        await state.update_data(round_id=999)
        m = _Msg("Doom")

        await pl.fsm_answer(m, session, state)

        assert "chiuso" in m.said.lower() and await state.get_state() is None

    async def test_a_state_with_no_round_id_at_all_is_survived(self, session, state):
        await state.set_state(pl.GuessPlayStates.answering)
        m = _Msg("Doom")

        await pl.fsm_answer(m, session, state)

        assert await state.get_state() is None

    async def test_a_stale_state_after_solving_accepts_nothing_more(self, session, round_, state):
        """FSM state has no TTL (STEERING §8). A state re-armed after a win — a
        leftover from another chat, a restart, a manual deep-link — must not let
        the round be re-solved."""
        await _playing(session, round_, state)
        await pl.fsm_answer(_Msg("Doom"), session, state)
        solved_first = await _solved_at(session)
        await state.set_state(pl.GuessPlayStates.answering)
        await state.update_data(round_id=round_.id)
        m = _Msg("Doom")

        await pl.fsm_answer(m, session, state)

        assert "già" in m.said
        assert await _solved_at(session) == solved_first
        assert await state.get_state() is None

    async def test_a_stale_state_after_running_out_accepts_nothing_more(
        self, session, round_, state
    ):
        """Same shape, the other terminal state: out of attempts must stay out."""
        await _playing(session, round_, state)
        for _ in range(3):
            await pl.fsm_answer(_Msg("Quake"), session, state)
        await state.set_state(pl.GuessPlayStates.answering)
        await state.update_data(round_id=round_.id)
        m = _Msg("Doom")

        await pl.fsm_answer(m, session, state)

        assert "esauriti" in m.said.lower()
        assert await _solved_at(session) is None, "a spent budget cannot buy a win"
        assert await state.get_state() is None

    async def test_a_duplicate_attempt_number_is_reported_not_charged(
        self, session, round_, state, monkeypatch
    ):
        """Two taps landing on the same attempt number."""
        await _playing(session, round_, state)

        async def _dup(*a, **kw):
            return gs.Attempt(
                recorded=False,
                verdict=Verdict(False, "ai"),
                attempt_no=1,
                attempts_left=0,
                solved=False,
                hint=None,
            )

        monkeypatch.setattr(gs, "record_attempt", _dup)
        m = _Msg("Quake")

        await pl.fsm_answer(m, session, state)

        assert "valutando" in m.said.lower()


class TestTheGuardOrderIsLoadBearing:
    """Every guard runs *before* the judge, and the reason is the same each time:
    the judge is a paid, rate-limited external call. A message a guard already
    rejected must not cost quota, or anyone who has run out of attempts gets an
    unlimited free channel to Groq just by typing.

    These assertions are what makes the order a fact instead of a comment — they
    were added after a mutation that moved the attempts check *after* the judge
    left the whole file green.
    """

    async def test_a_player_out_of_attempts_never_reaches_the_model(
        self, session, round_, state, judge
    ):
        await _playing(session, round_, state)
        for _ in range(3):
            await pl.fsm_answer(_Msg("Quake"), session, state)
        await state.set_state(pl.GuessPlayStates.answering)
        await state.update_data(round_id=round_.id)
        judge.clear()

        await pl.fsm_answer(_Msg("Doom"), session, state)

        assert judge == [], "a spent budget must not buy an API call"

    async def test_a_throttled_message_never_reaches_the_model(
        self, session, round_, state, judge, monkeypatch
    ):
        monkeypatch.setattr(pl.settings, "guess_answer_cooldown_seconds", 60)
        await _playing(session, round_, state)
        await pl.fsm_answer(_Msg("Quake"), session, state)
        judge.clear()

        await pl.fsm_answer(_Msg("Wolfenstein"), session, state)

        assert judge == []

    async def test_a_late_message_never_reaches_the_model(self, session, round_, state, judge):
        round_.time_limit_seconds = 60
        await session.flush()
        await _playing(session, round_, state)
        sess = await gs.get_session(session, round_.id, 7)
        sess.started_at = sess.started_at - timedelta(seconds=120)
        await session.flush()
        judge.clear()

        await pl.fsm_answer(_Msg("Doom"), session, state)

        assert judge == []

    async def test_a_message_to_a_closed_round_never_reaches_the_model(
        self, session, round_, state, judge
    ):
        await _playing(session, round_, state)
        round_.status = "finished"
        await session.flush()
        judge.clear()

        await pl.fsm_answer(_Msg("Doom"), session, state)

        assert judge == []

    async def test_an_already_solved_player_never_reaches_the_model(
        self, session, round_, state, judge
    ):
        await _playing(session, round_, state)
        await pl.fsm_answer(_Msg("Doom"), session, state)
        await state.set_state(pl.GuessPlayStates.answering)
        await state.update_data(round_id=round_.id)
        judge.clear()

        await pl.fsm_answer(_Msg("Doom"), session, state)

        assert judge == []

    async def test_an_empty_message_never_reaches_the_model(self, session, round_, state, judge):
        await _playing(session, round_, state)
        judge.clear()

        await pl.fsm_answer(_Msg(None), session, state)

        assert judge == []

    async def test_a_player_whose_answers_keep_coming_back_unjudged_is_paused(
        self, session, round_, state, judge, monkeypatch
    ):
        """The eighth guard, and the one production needed.

        With the judge failing on every call, the player must not keep feeding an
        endpoint that cannot answer. Past the un-judged allowance we stop before
        the model — and, because unjudged answers cost no attempts, the player's
        budget is still intact when the judge comes back.
        """
        monkeypatch.setattr(pl.settings, "guess_max_unverified", 2)

        async def _down(session_, round__, raw):
            judge.append(raw)
            return Verdict(correct=False, source="unavailable", verified=False)

        monkeypatch.setattr(guess_judge, "judge", _down)
        await _playing(session, round_, state)
        for _ in range(2):
            await pl.fsm_answer(_Msg("Quake"), session, state)
        judge.clear()

        msg = _Msg("Wolfenstein")
        await pl.fsm_answer(msg, session, state)

        assert judge == [], "past the allowance, stop before the model"
        assert await gs.attempts_left(session, round_, 7) == 3, "budget untouched"
        assert "giudice" in msg.said.lower()

    async def test_a_real_attempt_does_reach_the_model(self, session, round_, state, judge):
        """The mirror assertion: with every guard passed, the judge must run —
        otherwise the tests above would also pass on a handler that judges nothing."""
        await _playing(session, round_, state)
        judge.clear()

        await pl.fsm_answer(_Msg("Wolfenstein"), session, state)

        assert judge == ["Wolfenstein"]


class TestCooldown:
    async def test_a_throttled_message_does_not_spend_an_attempt(
        self, session, round_, state, monkeypatch
    ):
        monkeypatch.setattr(pl.settings, "guess_answer_cooldown_seconds", 60)
        await _playing(session, round_, state)
        await pl.fsm_answer(_Msg("Quake"), session, state)

        await pl.fsm_answer(_Msg("Wolfenstein"), session, state)

        assert await gs.attempts_left(session, round_, 7) == 2

    async def test_admins_are_not_exempt(self, session, round_, state, monkeypatch):
        """A game is a game: an admin who can hammer the judge has a better shot
        at the podium than everyone else."""
        monkeypatch.setattr(pl.settings, "guess_answer_cooldown_seconds", 60)
        monkeypatch.setattr("filters.admin_filter.settings.admin_ids", [7])
        await _playing(session, round_, state)
        await pl.fsm_answer(_Msg("Quake"), session, state)

        await pl.fsm_answer(_Msg("Wolfenstein"), session, state)

        assert await gs.attempts_left(session, round_, 7) == 2


class TestTheWaitSignal:
    """The judge is a network call. Silence while it runs reads as a dead bot."""

    async def test_the_player_sees_typing_while_the_judge_thinks(
        self, session, round_, state, monkeypatch
    ):
        import asyncio

        async def _slow(session_, round__, raw):
            await asyncio.sleep(0.02)
            return Verdict(correct=False, source="ai")

        monkeypatch.setattr(guess_judge, "judge", _slow)
        await _playing(session, round_, state)
        msg = _Msg("Quake")

        await pl.fsm_answer(msg, session, state)

        assert "typing" in msg.bot.actions

    async def test_the_signal_stops_on_its_own(self, session, round_, state, monkeypatch):
        """A chat action rather than a "⏳ attendi" message precisely so there is
        nothing to clean up: Telegram expires it, and the verdict is the next
        thing the player sees."""
        import asyncio

        async def _slow(session_, round__, raw):
            await asyncio.sleep(0.02)
            return Verdict(correct=True, source="ai")

        monkeypatch.setattr(guess_judge, "judge", _slow)
        await _playing(session, round_, state)
        msg = _Msg("Doom")

        await pl.fsm_answer(msg, session, state)

        before = len(msg.bot.actions)
        await asyncio.sleep(0.05)
        assert len(msg.bot.actions) == before, "the sender must be stopped"
        assert "Indovinato" in msg.said


class TestStaleButtons:
    """Only the newest message keeps its buttons.

    Five wrong answers used to leave five live «🚪 Esci» buttons scattered up the
    chat, all of them still working, none of them obviously the current one.
    """

    async def test_the_previous_message_loses_its_keyboard(self, session, round_, state):
        await _playing(session, round_, state)
        msg = _Msg("Quake")

        await pl.fsm_answer(msg, session, state)

        assert msg.bot.markup_cleared, "the superseded prompt must be stripped"

    async def test_a_failed_cleanup_never_breaks_the_answer(self, session, round_, state):
        """Cleanup is cosmetic; the verdict is not. A message too old to edit must
        not turn a correct answer into an error."""
        await _playing(session, round_, state)
        msg = _Msg("Doom")

        async def _boom(*a, **kw):
            raise RuntimeError("message is too old to edit")

        msg.bot.edit_message_reply_markup = _boom

        await pl.fsm_answer(msg, session, state)

        assert await _solved_at(session) is not None
        assert "Indovinato" in msg.said


class TestTheStatusLine:
    """The player should never have to guess where they stand.

    Before, the attempts left showed up only on a wrong answer and the deadline
    only once, on the way in — so the two numbers that decide how you play were
    the two you could not see.
    """

    async def test_a_wrong_answer_says_how_many_attempts_are_left(self, session, round_, state):
        await _playing(session, round_, state)
        msg = _Msg("Quake")

        await pl.fsm_answer(msg, session, state)

        assert "2" in msg.said, "two of three left"

    async def test_the_status_line_carries_the_deadline_as_a_wall_clock(
        self, session, round_, state
    ):
        """An absolute time, because no timer will ever send a «time's up!»."""
        round_.time_limit_seconds = 600
        await session.flush()
        await _playing(session, round_, state)
        msg = _Msg("Quake")

        await pl.fsm_answer(msg, session, state)

        sess = await gs.get_session(session, round_.id, 7)
        expected = schedule_service.to_local(gs.deadline(round_, sess))
        assert f"{expected:%H:%M}" in msg.said

    async def test_a_round_without_a_limit_shows_no_clock(self, session, round_, state):
        await _playing(session, round_, state)
        msg = _Msg("Quake")

        await pl.fsm_answer(msg, session, state)

        assert "scade" not in msg.said.lower()

    async def test_an_unjudged_answer_does_not_advance_the_counter(
        self, session, round_, state, monkeypatch
    ):
        async def _down(session_, round__, raw):
            return Verdict(correct=False, source="unavailable", verified=False)

        monkeypatch.setattr(guess_judge, "judge", _down)
        await _playing(session, round_, state)
        msg = _Msg("Quake")

        await pl.fsm_answer(msg, session, state)

        assert "3" in msg.said, "nothing was judged, so nothing was spent"


class TestQuit:
    async def test_an_old_quit_button_never_clears_a_new_creation_flow(self, state):
        await state.set_state("NewActivity:draft")
        await state.set_data({"title": "Draft to keep", "round_id": 999})
        await pl.cb_quit(_ResumeCb(""), state)
        assert await state.get_state() == "NewActivity:draft"
        assert (await state.get_data())["title"] == "Draft to keep"

    async def test_quitting_offers_a_way_back_in(self, session, round_, state):
        """Otherwise the only way to resume is to scroll the group back to the
        announcement and find the deep link again."""
        await _playing(session, round_, state)

        class _Cb:
            def __init__(self) -> None:
                self.message = _Msg()

            async def answer(self, *a, **kw):
                pass

        cb = _Cb()
        await pl.cb_quit(cb, state)

        buttons = [b.callback_data for row in cb.message.markups[-1].inline_keyboard for b in row]
        assert f"guess_play:resume:{round_.id}" in buttons

    async def test_the_resume_button_puts_the_player_back_in(self, session, round_, state):
        await _playing(session, round_, state)
        await pl.cb_quit(_ResumeCb(""), state)

        await pl.cb_resume(
            _ResumeCb(f"guess_play:resume:{round_.id}"),
            session,
            state,
            GuessPlayCb(action="resume", round_id=round_.id),
        )

        assert await state.get_state() == pl.GuessPlayStates.answering.state

    async def test_resuming_identifies_the_player_without_touching_the_message(
        self, session, round_, state
    ):
        """`callback.message` was sent by the BOT, so its `from_user` is the bot —
        the player id has to come from `callback.from_user`.

        Patching it onto the message would look like it works and then raise in
        production: aiogram's types are frozen pydantic models. `_ResumeCb.message`
        refuses the assignment for the same reason the real one does, so this test
        fails if anyone reaches for that shortcut again.
        """
        await pl.cb_quit(_ResumeCb(""), state)

        await pl.cb_resume(
            _ResumeCb(f"guess_play:resume:{round_.id}", bot_id=999),
            session,
            state,
            GuessPlayCb(action="resume", round_id=round_.id),
        )

        assert await gs.get_session(session, round_.id, 7) is not None, (
            "the session must belong to the player, not to the bot"
        )
        assert await gs.get_session(session, round_.id, 999) is None

    async def test_quitting_clears_the_state(self, session, round_, state):
        await _playing(session, round_, state)

        class _Cb:
            def __init__(self) -> None:
                self.message = _Msg()
                self.answered = 0

            async def answer(self, *a, **kw):
                self.answered += 1

        cb = _Cb()
        await pl.cb_quit(cb, state)

        assert await state.get_state() is None and cb.answered == 1

    async def test_quitting_after_the_game_ended_still_answers(
        self, session, round_, state
    ):
        """The «🚪 Esci» button can outlive the answering state — a finished game
        leaves its last one on screen. A state-gated handler would let that button
        match nothing and spin forever ("si blocca dopo alcuni tentativi");
        stateless, it always answers and clears the spinner."""
        await _playing(session, round_, state)
        await pl.fsm_answer(_Msg("Doom"), session, state)  # solve → state cleared
        assert await state.get_state() is None

        class _Cb:
            def __init__(self) -> None:
                self.message = _Msg()
                self.answered = 0

            async def answer(self, *a, **kw):
                self.answered += 1

        cb = _Cb()
        await pl.cb_quit(cb, state)

        assert cb.answered == 1, "the callback must be answered, not left spinning"
        assert "uscito" in cb.message.said.lower()

    async def test_a_terminal_reply_strips_the_last_live_button(
        self, session, round_, state
    ):
        """Solving used to leave the previous «🚪 Esci» button live on a game that
        was over. The terminal reply now strips it, so there is no orphan button to
        press in the first place."""
        await _playing(session, round_, state)
        await pl.fsm_answer(_Msg("Quake"), session, state)  # wrong → arms a button
        win = _Msg("Doom")

        await pl.fsm_answer(win, session, state)  # solve → strips the previous kb

        assert win.bot.markup_cleared, "the last live button must be stripped on a win"

    async def test_quitting_does_not_stop_the_clock(self, session, round_, state):
        """Otherwise «esci» is a pause button and the time limit means nothing."""
        round_.time_limit_seconds = 600
        await session.flush()
        await _playing(session, round_, state)
        started = (await gs.get_session(session, round_.id, 7)).started_at

        class _Cb:
            def __init__(self) -> None:
                self.message = _Msg()

            async def answer(self, *a, **kw):
                pass

        await pl.cb_quit(_Cb(), state)
        await pl.start_guess_session(_Msg(), session, state, round_.id)

        assert (await gs.get_session(session, round_.id, 7)).started_at == started

    async def test_resume_without_a_round_id_does_not_start_a_session(self, session, state):
        """A typed callback still permits the optional field, so the handler must
        stop it before it reaches the start-or-resume side effect."""
        callback = _ResumeCb("guess_play:resume:")
        await pl.cb_resume(
            callback,
            session,
            state,
            GuessPlayCb(action="resume"),
        )

        assert callback.message.answers == []
        assert await state.get_state() is None
