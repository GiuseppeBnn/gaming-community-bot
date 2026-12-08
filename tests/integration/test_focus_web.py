from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import time
from datetime import timedelta
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlencode

import pytest
from aiohttp.test_utils import TestClient, TestServer
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

import focus_web as web
from config_data.config import settings
from database.models import AdminAction, GuessAttempt, GuessSession, User
from services import focus_game, group_registry, guess_judge, guess_service as game
from utils import cooldown

TOKEN = "1234567890:AAFtesttoken_ci"


def signed(uid=22, payload="play_1", age=0):
    fields = dict(auth_date=str(int(time.time()) - age), start_param=payload,
                  user=json.dumps(dict(id=uid, first_name="Player")))
    key = hmac.digest(b"WebAppData", TOKEN.encode(), hashlib.sha256)
    fields["hash"] = hmac.new(key, "\n".join(f"{k}={v}" for k, v in sorted(fields.items())).encode(),
                              hashlib.sha256).hexdigest()
    return urlencode(fields)


@pytest.fixture
async def pilot(engine, session, user_factory, monkeypatch):
    for uid in (11, 22, 33):
        await user_factory(uid, onboarding_completed=True)
    r = await game.create_round(session, kind="guess", creator_tg_id=11, title="Cartuccia",
                                group_id=-77, media_kind="photo", media_file_id="private-file",
                                answer="Metal Gear Solid 2", aliases=["MGS2"], hints=[(1, "Tanker")],
                                max_attempts=3, time_limit_seconds=120)
    r.status = "ready"
    await session.commit()
    monkeypatch.setattr(settings, "fuori_campo_app", "fuoricampo")
    monkeypatch.setattr(settings, "bot_token", TOKEN)
    monkeypatch.setattr(settings, "admin_ids", [11])
    monkeypatch.setattr(group_registry, "_effective", -77)
    bot = SimpleNamespace(get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member")),
                          get_chat_administrators=AsyncMock(return_value=[]))
    with Image.new("RGB", (153, 90)) as img, BytesIO() as data:
        for i in range(9):
            x, y = i%3*51, i//3*30
            img.paste((i*24, 60, 200), (x,y,x+51,y+30))
        img.save(data, format="PNG")
        download = AsyncMock(return_value=data.getvalue())
    monkeypatch.setattr(web.telegram_photo, "download", download)
    app = web.make_app(bot, async_sessionmaker(engine, expire_on_commit=False, autoflush=False))
    async with TestClient(TestServer(app)) as client:
        async def post(action="view", *, uid=22, setup=False, launch=None, reset=True, **kw):
            if reset:
                cooldown.reset()
            return await client.post("/api", headers={"X-Telegram-Init-Data":
                launch if launch is not None else signed(uid, ("setup_" if setup else "play_")+str(r.id))},
                json=dict(action=action, **kw))
        async def start():
            r.status = "running"
            r.focus_cell = 4
            r.started_at = game.now()
            await session.commit()
        yield SimpleNamespace(post=post, client=client, r=r, start=start, bot=bot, download=download)
    cooldown.reset()


async def test_admin_preview_save_cas_disable_and_client_assets(pilot, session):
    for path in ("/", "/board.css", "/board.js"):
        resp = await pilot.client.get(path)
        assert resp.status == 200 and resp.headers["Cache-Control"] == "no-store"
    assert (await pilot.client.get("/private-file")).status == 404
    async def setup(action, **kw):
        return await pilot.post(action, uid=11, setup=True, **kw)
    preview = await (await setup("view")).json()
    assert len(preview["tiles"]) == 9 and preview["cell"] is None
    assert (await setup("save", cell=True)).status == 400
    assert (await (await setup("save", cell=0, previous=None)).json())["cell"] == 0
    assert (await setup("save", cell=3, previous=None)).status == 409
    assert (await (await setup("save", cell=None, previous=0)).json())["cell"] is None
    assert len((await session.scalars(select(AdminAction.id))).all()) == 2
    assert pilot.download.await_count == 1
    assert (await pilot.post(setup=True)).status == 403
    assert (await pilot.post()).status == 403  # classic rounds are never a source
    await pilot.start()
    assert (await setup("save", cell=None, previous=4)).status == 410


async def test_real_crops_personal_progress_budget_resume_and_exact_alias(pilot, session):
    await pilot.start()
    view = await (await pilot.post()).json()
    assert view["choices"] == [1,3,5,7] and set(view["tiles"]) == {"4"}
    assert "private-file" not in str(view) and "Metal Gear" not in str(view)
    with Image.open(BytesIO(base64.b64decode(view["tiles"]["4"]))) as img:
        assert img.size == (51,30) and abs(img.getpixel((20,10))[0] - 96) < 4
    assert (await pilot.post("open", cell=0, revision=view["revision"])).status == 400
    step = await (await pilot.post("open", cell=1, revision=view["revision"])).json()
    assert (await pilot.post("open", cell=3, revision=view["revision"])).status == 409
    assert (await (await pilot.post()).json()) == step
    assert (await (await pilot.post(uid=33)).json())["reveals"] == 2
    end = await (await pilot.post("open", cell=0, revision=step["revision"])).json()
    assert not end["choices"] and end["reveals"] == 0 and end["left"] == 3
    assert (await pilot.post("open", cell=2, revision=end["revision"])).status == 400
    assert (await pilot.post("answer", answer=" ", revision=end["revision"])).status == 400
    solved = await (await pilot.post("answer", answer="MGS2", revision=end["revision"])).json()
    assert solved["solved"] and solved["left"] == 2
    assert (await pilot.post("answer", answer="MGS2", revision=end["revision"])).status == 409
    assert len((await session.scalars(select(GuessAttempt.id))).all()) == 1


async def test_no_signed_launch_or_no_authorization_never_delivers_media(pilot, session, monkeypatch):
    for launch in ("", "evil", signed().replace("play_1","setup_1"), signed(age=3602),
                   signed(age=-90), signed(payload="play_4000000000"), signed(payload="wrong")):
        assert (await pilot.post(launch=launch)).status == 401
    await pilot.start()
    assert (await pilot.post("save")).status == 400
    assert (await pilot.post(uid=404)).status == 403
    u = await session.get(User, 22)
    u.onboarding_completed = False
    await session.commit()
    assert (await pilot.post()).status == 403
    u.onboarding_completed, u.is_banned = True, True
    await session.commit()
    assert (await pilot.post()).status == 403
    pilot.bot.get_chat_member.side_effect = TimeoutError()
    assert (await pilot.post(uid=33)).status == 403
    monkeypatch.setattr(settings, "fuori_campo_app", "")
    assert (await pilot.post()).status == 404
    pilot.download.assert_not_awaited()


async def test_delayed_judge_does_not_hold_lock_or_record_after_close(pilot, engine, monkeypatch):
    await pilot.start()
    view = await (await pilot.post()).json()
    started, finish = asyncio.Event(), asyncio.Event()
    async def slow(*args):
        started.set()
        await finish.wait()
        return guess_judge.Verdict(True, "ai")
    monkeypatch.setattr(guess_judge, "resolve", slow)
    request = asyncio.create_task(pilot.post("answer", revision=view["revision"], answer="MGS2"))
    await asyncio.wait_for(started.wait(), 3)
    assert (await pilot.post()).status == 429
    async with async_sessionmaker(engine)() as db:
        assert await game.claim_close(db, pilot.r.id) is None
        await db.commit()
    finish.set()
    assert (await request).status == 410
    async with async_sessionmaker(engine)() as db:
        assert not (await db.scalars(select(GuessAttempt.id))).all()


async def test_degraded_judge_series_and_personal_deadline(pilot, session, monkeypatch):
    await pilot.start()
    s = await (await pilot.post()).json()
    judge = AsyncMock(side_effect=[guess_judge.Verdict(False, "unavailable", verified=False),
                                   guess_judge.Verdict(False, "ai", same_series=True)])
    monkeypatch.setattr(guess_judge, "resolve", judge)
    same = await (await pilot.post("answer", answer="MGS", revision=s["revision"])).json()
    assert same["left"] == 3 and "nessun tentativo" in same["notice"]
    hint = await (await pilot.post("answer", answer="MGS", revision=same["revision"])).json()
    assert hint["left"] == 2 and "Saga corretta" in hint["notice"] and "Tanker" in hint["notice"]
    p = (await session.scalars(select(GuessSession))).one()
    p.started_at -= timedelta(minutes=5)
    await session.commit()
    assert (await pilot.post()).status == 410
    assert (await pilot.post("answer", answer="MGS2", revision=hint["revision"])).status == 410
    assert judge.await_count == 2


async def test_failed_image_has_no_player_clock_or_paid_retry(pilot, session):
    await pilot.start()
    pilot.download.side_effect = TimeoutError
    assert (await pilot.post()).status == 503
    assert not (await session.scalars(select(GuessSession.id))).all()


async def test_round_expired_even_before_scheduler_and_no_wrong_group(pilot, session, monkeypatch):
    await pilot.start()
    monkeypatch.setattr(group_registry, "_effective", -88)
    assert (await pilot.post()).status == 403
    monkeypatch.setattr(group_registry, "_effective", -77)
    pilot.r.closes_at = game.now() - timedelta(seconds=1)
    await session.commit()
    assert (await pilot.post()).status == 410
    assert not (await session.scalars(select(GuessSession.id))).all()
    pilot.download.assert_not_awaited()


async def test_paid_judge_not_called_when_throttled_or_outage_cap_is_reached(pilot, session, monkeypatch):
    await pilot.start()
    v = await (await pilot.post()).json()
    monkeypatch.setattr(guess_judge, "resolve", AsyncMock(side_effect=AssertionError))
    cooldown.reset()
    cooldown.mark("guess_answer", 22)
    assert (await pilot.post("answer", answer="Quake", revision=v["revision"], reset=False)).status == 429
    monkeypatch.setattr(settings, "guess_max_unverified", 0)
    assert (await pilot.post("answer", answer="Quake", revision=v["revision"])).status == 503
    assert not (await session.scalars(select(GuessAttempt.id))).all()


async def test_restart_reopens_durable_state_but_not_a_stale_turn(pilot, session, monkeypatch):
    await pilot.start()
    first = await (await pilot.post()).json()
    async def restart_before_verdict(*_):
        assert await game.claim_close(session, pilot.r.id) is None
        assert await game.reset_round(session, pilot.r.id)
        await game.set_status(session, pilot.r.id, "running")
        await game.start_or_resume(session, pilot.r.id, 22)
        await session.commit()
        return guess_judge.Verdict(True, "exact")
    monkeypatch.setattr(guess_judge, "resolve", restart_before_verdict)
    assert (await pilot.post("answer", answer="MGS2", revision=first["revision"])).status == 409
    fresh = await (await pilot.post()).json()
    assert fresh["revision"] != first["revision"] and fresh["left"] == 3 and not fresh["solved"]


async def test_aggregate_only_reports_first_choice_after_three(pilot, session):
    await pilot.start()
    for i, path in enumerate(("", "10", "15", "3")):
        p = await game.start_or_resume(session, pilot.r.id, i+100)
        p.focus_path = path
        p.solved_at = game.now() if not path else None
        await session.flush()
        recap = await focus_game.recap(session, pilot.r.id)
        assert ("Prima pista" in recap) == (i == 3)
    assert "alto al centro (2)" in recap and "1 su 4" in recap


def test_source_too_small_and_orthogonal_neighbours():
    with Image.new("RGB", (6, 90)) as img, BytesIO() as buf:
        img.save(buf, format="PNG")
        with pytest.raises(ValueError):
            focus_game.tiles(buf.getvalue())
    assert focus_game.options([0]) == [1, 3]
    assert focus_game.options([4, 1, 0]) == []


@pytest.mark.pg
async def test_two_independent_pg_connections_cannot_spend_the_same_opening(pg_sessions, pg_user_factory):
    await pg_user_factory(22, onboarding_completed=True)
    async with pg_sessions() as db:
        r = await game.create_round(db, kind="guess", creator_tg_id=11, title="Cartuccia",
                                    group_id=-77, media_kind="photo", media_file_id="private-file",
                                    answer="Doom", aliases=[], hints=[], max_attempts=3, time_limit_seconds=0)
        r.status, r.focus_cell = "running", 4
        rid = r.id
        await game.start_or_resume(db, rid, 22)
        await db.commit()
    barrier = asyncio.Barrier(2)
    async def open_cell(cell):
        async with pg_sessions() as db:
            p = await game.get_session(db, rid, 22)
            assert p.focus_path == ""
            await barrier.wait()
            # Even a stale writer that read before the other committed cannot overwrite it.
            assert await focus_game.member_round(db, 22, rid, -77, lock=True)
            ok = await focus_game.discover(db, p, cell)
            await db.commit()
            return ok
    assert sorted(await asyncio.gather(open_cell(1), open_cell(3))) == [False, True]
    async with pg_sessions() as db:
        assert (await game.get_session(db, rid, 22)).focus_path in ("1", "3")


async def test_api_parse_listener_and_cache(pilot, session, monkeypatch):
    bad = await pilot.client.post("/api", headers={"X-Telegram-Init-Data": signed()}, data="{")
    assert bad.status == 400
    await pilot.start()
    for file_id in ("one","two","three","one"):
        pilot.r.media_file_id = file_id
        await session.commit()
        assert (await pilot.post()).status == 200
    assert pilot.download.await_count == 4
    site = AsyncMock()
    monkeypatch.setattr(web.web, "TCPSite", lambda *args: site)
    runner = await web.start(pilot.bot)
    await runner.cleanup()
    site.start.side_effect = OSError("address in use")
    with pytest.raises(OSError):
        await web.start(pilot.bot)
