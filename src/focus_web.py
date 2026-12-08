"""Telegram Mini App HTTP boundary. One signed launch, one round, no public media route."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from pathlib import Path

from aiogram.utils.web_app import safe_parse_webapp_init_data
from aiohttp import web

from config_data.config import settings
from database.connection import async_session_maker
from filters.admin_filter import is_admin
from services import admin_service, focus_game, group_registry, guess_judge, guess_service, telegram_photo
from utils import cooldown

log = logging.getLogger(__name__)
ASSETS = Path(__file__).with_name("focus_ui")


def launch(raw):
    try:
        data = safe_parse_webapp_init_data(settings.bot_token, raw)
        match = re.fullmatch(r"(setup|play)_([1-9][0-9]{0,9})", data.start_param or "")
        age = time.time() - data.auth_date.timestamp()
        if not match or not data.user or not -30 <= age <= 3600 or int(match[2]) > 2**31-1:
            raise ValueError
        return data.user.id, match[1] == "setup", int(match[2])
    except (ValueError, TypeError, OverflowError):
        raise web.HTTPUnauthorized(text="Riapri la partita dal suo messaggio Telegram.") from None


def active(round_, player=None):
    until = guess_service.deadline(round_, player)
    if until and guess_service.now() >= until:
        raise web.HTTPGone(text="Tempo scaduto. Il risultato arriva nel gruppo.")


def revision(player):
    return f"{player.started_at.isoformat()}/{player.attempts_used}/{player.focus_path}"


def player_view(r, p, left, pictures, notice=""):
    visible = [r.focus_cell, *map(int, p.focus_path)]
    until = guess_service.deadline(r, p)
    return web.json_response(dict(
        title=r.title, description=r.description, solved=p.solved_at is not None, left=left,
        reveals=2-len(p.focus_path), notice=notice, revision=revision(p),
        choices=focus_game.options(visible) if left and not p.solved_at else [],
        tiles={i: pictures[i] for i in visible}, until=until.isoformat() + "Z" if until else None,
    ))


def make_app(bot, sessions=async_session_maker):
    cache = {}  # Two bounded boards; source bytes are never retained.
    decoding = asyncio.Lock()
    busy: set[int] = set()

    async def board(file_id):
        async with decoding:
            if file_id not in cache:
                try:
                    async with asyncio.timeout(16):
                        data = await telegram_photo.download(bot, file_id)
                    result = await asyncio.to_thread(focus_game.tiles, data)
                except Exception as exc:
                    log.warning("Focus screenshot unavailable error=%s", type(exc).__name__)
                    raise web.HTTPServiceUnavailable(text="Immagine non disponibile. Riprova.") from None
                if len(cache) >= 2:
                    del cache[next(iter(cache))]
                cache[file_id] = result
            return cache[file_id]

    async def authorized_round(db, uid, rid, setup, *, lock=False):
        group = group_registry.get_group_id()
        r = await focus_game.member_round(db, uid, rid, group, lock=lock)
        if not group or not r or (not setup and r.focus_cell is None):
            raise web.HTTPForbidden(text="Completa /start e usa il link del tuo gruppo.")
        if r.status != ("ready" if setup else "running"):
            raise web.HTTPGone(text="Questa partita non è disponibile.")
        if not setup:
            active(r)
        return r

    async def api(request):
        if not settings.fuori_campo_app:
            raise web.HTTPNotFound()
        uid, setup, rid = launch(request.headers.get("X-Telegram-Init-Data", ""))
        try:
            body = await request.json()
        except (ValueError, RecursionError):
            raise web.HTTPBadRequest(text="Richiesta non valida.") from None
        action = body.get("action") if isinstance(body, dict) else None
        if action not in (("view", "save") if setup else ("view", "open", "answer")):
            raise web.HTTPBadRequest(text="Azione non valida.")
        if uid in busy or len(busy) >= 24 or cooldown.remaining("focus_web", uid, 0.35):
            raise web.HTTPTooManyRequests(text="Un attimo: attendi e riprova.")
        busy.add(uid)
        cooldown.mark("focus_web", uid)
        try:
            if (not await group_registry.verify_current_member(bot, uid)
                    or (setup and not await is_admin(bot, uid))):
                raise web.HTTPForbidden(text="Partita non accessibile.")
            async with sessions() as db:
                r = await authorized_round(db, uid, rid, setup)
                file_id = r.media_file_id
            pictures = await board(file_id)
            cell = body.get("cell")
            notice = ""
            async with sessions() as db:
                r = await authorized_round(db, uid, rid, setup, lock=True)
                if setup:
                    if action == "save":
                        if "cell" not in body or (cell is not None and (type(cell) is not int or not 0 <= cell < 9)):
                            raise web.HTTPBadRequest(text="Scegli un dettaglio valido.")
                        if body.get("previous") != r.focus_cell:
                            raise web.HTTPConflict(text="Un altro admin ha modificato il round. Aggiorna.")
                        if not await focus_game.select_start(db, r, cell):
                            raise web.HTTPConflict(text="Il round è cambiato. Aggiorna.")
                        await admin_service.log_action(db, uid, "focus_config", group_id=r.group_id,
                                                       detail=f"round={rid} cell={cell}")
                        await db.commit()
                        notice = "Salvato. Puoi tornare alla scheda evento e avviare."
                    return web.json_response(dict(setup=True, title=r.title, cell=r.focus_cell,
                                                   tiles=pictures, notice=notice))

                p = await guess_service.start_or_resume(db, rid, uid)
                active(r, p)
                # The session timestamp also fences a stale tab after an admin rerun.
                before = revision(p)
                visible = [r.focus_cell, *map(int, p.focus_path)]
                available = focus_game.options(visible)
                left = await guess_service.attempts_left(db, r, uid)
                if action != "view" and (body.get("revision") != before or p.solved_at or not left):
                    raise web.HTTPConflict(text="La partita è cambiata. Aggiorna il tabellone.")
                if action == "open":
                    if type(cell) is not int or cell not in available:
                        raise web.HTTPBadRequest(text="Scegli un riquadro confinante evidenziato.")
                    if not await focus_game.discover(db, p, cell):
                        raise web.HTTPConflict(text="Il tabellone è cambiato. Aggiorna.")
                if action != "answer":
                    reply = player_view(r, p, left, pictures)
                    await db.commit()
                    return reply
                raw = body.get("answer")
                if not isinstance(raw, str) or not 1 <= len(raw.strip()) <= 200:
                    raise web.HTTPBadRequest(text="Scrivi un titolo, massimo 200 caratteri.")
                if not await guess_service.unverified_left(db, r, uid):
                    raise web.HTTPServiceUnavailable(text="Il giudice non risponde. I tentativi sono salvi.")
                if cooldown.remaining("guess_answer", uid, settings.guess_answer_cooldown_seconds):
                    raise web.HTTPTooManyRequests(text="Attendi qualche secondo prima di un altro titolo.")
                cooldown.mark("guess_answer", uid)
                prepared = await guess_judge.prepare(db, r, raw.strip())
                answer = r.answer
                await db.commit()

            # No transaction or round lock spans the provider call.
            verdict = await guess_judge.resolve(prepared, answer, rid)
            async with sessions() as db:
                r = await authorized_round(db, uid, rid, False, lock=True)
                p = await guess_service.get_session(db, rid, uid)
                if p is None:
                    raise web.HTTPConflict(text="Round riproposto. Riapri la partita.")
                active(r, p)
                if before != revision(p) or p.solved_at:
                    raise web.HTTPConflict(text="Partita aggiornata. Riapri il tabellone.")
                outcome = await guess_service.record_attempt(db, r, uid, raw.strip(), verdict)
                if not outcome.recorded:
                    raise web.HTTPConflict(text="Tentativo già ricevuto. Aggiorna.")
                notice = ("Indovinato!" if outcome.solved else
                          "Verdetto non disponibile: nessun tentativo perso." if not verdict.verified else
                          "Saga corretta! Cerca il capitolo esatto." if verdict.same_series else "Non è questo gioco.")
                if outcome.hint and verdict.verified:
                    notice += " Indizio: " + outcome.hint
                await db.refresh(p)
                left = await guess_service.attempts_left(db, r, uid)
                reply = player_view(r, p, left, pictures, notice)
                await db.commit()
                return reply
        finally:
            busy.discard(uid)

    async def asset(request):
        name = request.match_info.get("name", "index.html")
        if name not in ("index.html", "board.js", "board.css"):
            raise web.HTTPNotFound()
        return web.FileResponse(ASSETS / name)

    app = web.Application(client_max_size=4096)
    app.router.add_post("/api", api)
    app.router.add_get("/", asset)
    app.router.add_get("/{name}", asset)

    async def headers(request, response):
        response.headers.update({
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; script-src 'self' https://telegram.org; "
            "style-src 'self' 'unsafe-inline'; img-src data:; connect-src 'self'; base-uri 'none'; form-action 'none'",
        })
    app.on_response_prepare.append(headers)
    return app


async def start(bot):
    runner = web.AppRunner(make_app(bot), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, settings.fuori_campo_bind, 8086).start()
    except BaseException:
        await runner.cleanup()
        raise
    return runner
