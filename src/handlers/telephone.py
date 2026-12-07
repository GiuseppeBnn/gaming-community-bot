"""Telegram orchestration for the private, restart-safe image relay."""

from __future__ import annotations

import asyncio
import logging
import traceback
from weakref import WeakValueDictionary

from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    ForceReply,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
    ReplyParameters,
)
from aiogram.utils.deep_linking import create_start_link
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from config_data.config import settings
from handlers.callbacks import EventCb, TelephoneCb
from filters.admin_filter import IsAdminCallbackFilter
from services import (
    admin_service,
    ai_budget,
    group_registry,
    image_service,
    telephone_comparison,
    telephone_service as game,
)
from utils.text import esc

router = Router()
log = logging.getLogger(__name__)
# Presentation only, never the claim/money authority. Weak entries cannot grow
# forever; SQL fences remain authoritative across processes and restarts.
_card_locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()
_REASONS = {
    "disabled": "La staffetta non è abilitata.",
    "closed": "Questa staffetta è terminata o scaduta.",
    "busy": "Qualcuno ha appena preso la staffetta. Riprova più tardi!",
    "seen": "Hai già visto un passaggio: in questa catena si partecipa una sola volta.",
    "resume": "La staffetta è già tua: rispondi al messaggio privato con l'immagine o la richiesta iniziale. Il tempo non riparte.",
    "retry": "Il tuo passaggio è in pausa. Puoi riprovare una sola volta o lasciare la staffetta; non ci sono tentativi automatici.",
}


def _retry_keyboard(game_id: int):
    b = InlineKeyboardBuilder()
    b.button(
        text="🎨 Riprova una volta",
        callback_data=TelephoneCb(action="retry", game_id=game_id).pack(),
    )
    b.button(
        text="Lascia la staffetta",
        callback_data=TelephoneCb(action="leave", game_id=game_id).pack(),
    )
    b.adjust(1)
    return b.as_markup()


_member = group_registry.verify_current_member
REVEAL_LINK_PREFIX = "telr_"
_MAX_GAME_ID = 2**31 - 1
_REVEAL_UNAVAILABLE = "Link non disponibile."


def _stage_photo(view: game.View, number: int) -> tuple[InputMediaPhoto, InlineKeyboardMarkup | None]:
    stage = view.stages[number - 1]
    caption = (
        f"📞 <b>Telefono senza fili #{view.id}</b>\n"
        f"<b>Passaggio {number}/{len(view.stages)}</b> · {esc(stage.author)}\n\n"
        f"{esc(stage.description)}"
    )
    kb = None
    if len(view.stages) > 1:
        # Direct access to every step: an unavailable old photo can't block the reader.
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(
                text=f"• {i} •" if i == number else str(i),
                callback_data=TelephoneCb(action="read", game_id=view.id, stage=i).pack(),
            )
            for i in range(1, len(view.stages) + 1)
        ]])
    return InputMediaPhoto(media=stage.file_id, caption=caption, parse_mode="HTML"), kb


async def _reveal_link(bot: Bot, game_id: int) -> str | None:
    try:
        return await create_start_link(bot, f"{REVEAL_LINK_PREFIX}{game_id}")
    except Exception as exc:  # noqa: BLE001 — missing username must not suppress the reveal
        log.info("Telephone reveal link unavailable error=%s", type(exc).__name__)
        return None


def _final_caption(view: game.View, photo_line: str) -> str:
    ending = (
        "🏁 Catena completa!"
        if view.reason == "completed"
        else "🏁 Staffetta chiusa: ecco la catena raccolta."
    )
    return (
        f"📞 <b>Telefono senza fili #{view.id}</b>\n{ending}\n\n"
        f"💭 <b>La scena di partenza</b>\n{esc(view.stages[0].description)}\n\n"
        f"{photo_line}"
    )


async def _edit_photo(
    bot: Bot, chat_id: int, anchor: int, media: InputMediaPhoto,
    kb: InlineKeyboardMarkup | None,
) -> Message | bool | None:
    try:
        return await bot.edit_message_media(
            chat_id=chat_id, message_id=anchor, media=media, reply_markup=kb,
            request_timeout=15,
        )
    except TelegramBadRequest as exc:
        if "message is not modified" not in exc.message.lower():
            raise
        return None


async def _publish_final_photo(
    bot: Bot, session: AsyncSession, view: game.View, group_id: int, anchor: int,
) -> bool:
    link = await _reveal_link(bot, view.id)
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔎 Com’è successo?", url=link),
    ]]) if link else None
    reader_hint = "" if link else f"\n\nIn privato: /start {REVEAL_LINK_PREFIX}{view.id}"
    photo: str | BufferedInputFile | None = view.comparison_file_id
    if len(view.stages) > 1 and photo is None:
        claimed = await game.claim_comparison(session, view.id)
        await session.commit()
        if not claimed:
            return False  # A concurrent publisher owns the first attempt and notice.
        try:
            jpeg = await telephone_comparison.build(
                bot, view.stages[0].file_id, view.stages[-1].file_id,
            )
            photo = BufferedInputFile(jpeg, filename="prima-e-dopo.jpg")
        except Exception as exc:  # noqa: BLE001 — the optional collage must not block the final photo
            log.info("Telephone comparison unavailable game=%s error=%s", view.id, type(exc).__name__)
    if photo:
        media = InputMediaPhoto(
            media=photo,
            caption=_final_caption(view, "🖼 <b>Prima</b> (sinistra) · <b>Dopo</b> (destra)") + reader_hint,
            parse_mode="HTML",
        )
        try:
            edited = await _edit_photo(bot, group_id, anchor, media, kb)
        except TelegramAPIError as exc:
            log.info("Telephone comparison not published game=%s error=%s", view.id, type(exc).__name__)
        else:
            if isinstance(photo, BufferedInputFile) and isinstance(edited, Message) and edited.photo:
                await game.save_comparison(session, view.id, edited.photo[-1].file_id)
                await session.commit()
            return True
    label = "🌀 L’ultima immagine della catena." if len(view.stages) > 1 else "🖼 L’unica immagine della catena."
    last = InputMediaPhoto(
        media=view.stages[-1].file_id, caption=_final_caption(view, label) + reader_hint,
        parse_mode="HTML",
    )
    try:
        await _edit_photo(bot, group_id, anchor, last, kb)
    except TelegramBadRequest:
        # If the last file is gone, retain a usable entry on a text or legacy photo anchor.
        kwargs = dict(chat_id=group_id, message_id=anchor, reply_markup=kb, request_timeout=15)
        caption = _final_caption(view, "Ultima immagine non disponibile.") + reader_hint
        try:
            await bot.edit_message_text(text=caption, parse_mode="HTML", **kwargs)
        except TelegramBadRequest as exc:
            error = exc.message.lower()
            if "no text in the message" in error:
                await bot.edit_message_caption(caption=caption, parse_mode="HTML", **kwargs)
            elif "message is not modified" not in error:
                raise
    return True


async def publish_card(bot, session: AsyncSession, game_id: int) -> None:
    if not settings.telephone_enabled:
        return
    lock = _card_locks.setdefault(game_id, asyncio.Lock())
    async with lock:
        view = await game.get_view(session, game_id)
        await session.rollback()  # never hold a DB transaction over Telegram
        if view is None or not view.group_id or view.status == "ready":
            return
        anchor = view.anchor
        b = InlineKeyboardBuilder()
        if view.status == "running":
            b.button(
                text="📞 Prendo la staffetta",
                url=await create_start_link(bot, f"telefono_{game_id}"),
            )
            activity = (
                "⏸️ Immagine non riuscita: passaggio recuperabile."
                if view.kind == "retry"
                else "🎨 Sto creando l'immagine."
                if view.kind == "generating"
                else (
                    "✍️ Un partecipante ha la staffetta." if view.token else "🟢 Passaggio libero!"
                )
            )
            text = (
                f"📞 <b>Telefono senza fili #{game_id}</b>\n\n"
                f"Passaggio <b>{view.stage}/{game.STAGES}</b> · {activity}\n\n"
                "Il primo inventa una scena; gli altri vedono solo l'ultima immagine "
                "e la descrivono in privato. L'AI ridisegna alla cieca.\n"
                "4 persone diverse · 150 caratteri · 2 minuti per scrivere.\n"
                "Alla fine confrontiamo prima e dopo e sveliamo la catena! "
                "La partita si chiude entro 30 minuti."
            )
        reveal = view.status == "finished" and bool(view.stages)
        if view.status != "running":
            ending = (
                "🏁 Staffetta chiusa."
                if reveal else "Staffetta chiusa senza immagini: riproviamo un'altra volta!"
            )
            text = f"📞 <b>Telefono senza fili #{game_id}</b>\n{ending}"
        if anchor is None:
            # Initial publication has a Telegram send/DB-save crash window.
            message = await bot.send_message(
                view.group_id, text, reply_markup=b.as_markup(), parse_mode="HTML",
            )
            anchor = message.message_id
            await game.set_anchor(session, game_id, anchor)
            await session.commit()
        elif not reveal:
            try:
                await bot.edit_message_text(
                    chat_id=view.group_id,
                    message_id=anchor,
                    text=text,
                    reply_markup=b.as_markup(),
                    parse_mode="HTML",
                )
            except TelegramBadRequest as exc:
                if "message is not modified" not in exc.message.lower():
                    raise
        if reveal and not await _publish_final_photo(bot, session, view, view.group_id, anchor):
            return
        if view.status == "finished" and not view.announced:
            claimed = await game.claim_reveal_notice(session, game_id)
            await session.commit()
            if claimed:
                # Best-effort, at-most-once notification. A crash here may
                # lose the ping, but later refreshes won't duplicate it.
                await bot.send_message(
                    view.group_id,
                    "📞 Staffetta conclusa! Il risultato è nella card qui sopra 👆"
                    if view.stages
                    else "📞 Staffetta chiusa senza immagini. Riproviamo un'altra volta!",
                    reply_parameters=ReplyParameters(
                        message_id=anchor, allow_sending_without_reply=True
                    ),
                )


async def _refresh(bot, session: AsyncSession, game_id: int) -> None:
    try:
        await publish_card(bot, session, game_id)
    except Exception as exc:  # noqa: BLE001 — Telegram cannot roll back a durable turn
        await session.rollback()
        log.warning("Telephone card unavailable game=%s error=%s", game_id, type(exc).__name__)


async def start_creation(
    message: Message, state: FSMContext, creator_id: int, session: AsyncSession
) -> None:
    if not settings.telephone_enabled:
        return
    await state.clear()
    try:
        game_id = await game.create(session, creator_id)
    except ValueError as exc:
        await session.rollback()
        await message.answer(esc(str(exc)))
        return
    await admin_service.log_action(
        session, creator_id, "telephone_create", detail=f"game={game_id}"
    )
    await session.commit()
    b = InlineKeyboardBuilder()
    b.button(
        text="📞 Apri la staffetta",
        callback_data=EventCb(action="item", task_type=game.GAME_TYPE, item_id=game_id).pack(),
    )
    await message.answer(
        "📞 Staffetta pronta: 4 immagini, 4 persone, massimo 30 minuti. Nessun premio in CoInn/XP. Avviala o programmala dagli Eventi.",
        reply_markup=b.as_markup(),
    )


@router.callback_query(
    TelephoneCb.filter(F.action == "create"),
    IsAdminCallbackFilter(),
    F.message.chat.type == "private",
)
async def create(callback: CallbackQuery, state: FSMContext, db_session: AsyncSession) -> None:
    if not settings.telephone_enabled:
        await callback.answer("Azione non disponibile.")
        return
    await callback.answer()
    await start_creation(callback.message, state, callback.from_user.id, db_session)


async def join(message: Message, state: FSMContext, session: AsyncSession, game_id: int) -> None:
    if not settings.telephone_enabled:
        await message.answer("Link non disponibile. Usa /comandi per le attività disponibili.")
        return
    if message.chat.type != "private":
        await session.rollback()
        return
    if await state.get_state():
        await session.rollback()
        await message.answer(
            "Concludi o annulla prima l'altra operazione, poi riapri la staffetta."
        )
        return
    await session.rollback()
    if not await _member(message.bot, message.from_user.id):
        await message.answer("Non riesco a verificare l'accesso al gruppo. Riprova più tardi.")
        return
    c, reason = await game.claim(
        session,
        game_id,
        message.from_user.id,
        message.from_user.full_name,
        group_registry.get_group_id(),
    )
    await session.commit()
    if c is None:
        await message.answer(
            _REASONS[reason], reply_markup=_retry_keyboard(game_id) if reason == "retry" else None
        )
        return
    prompt = (
        "📞 Inventa una scena buffa in massimo 150 caratteri."
        if c.stage == 1
        else "📞 Descrivi SOLO quello che vedi in massimo 150 caratteri: il prossimo vedrà il disegno ricreato dalla tua descrizione."
    ) + "\nHai 2 minuti. Rispondi a questo messaggio. Non condividere il passaggio nel gruppo!"
    try:
        if c.previous_file_id:
            sent = await message.bot.send_photo(
                c.user_id,
                c.previous_file_id,
                caption=prompt,
                reply_markup=ForceReply(selective=True),
                protect_content=True,
                request_timeout=20,
            )
        else:
            sent = await message.bot.send_message(
                c.user_id,
                prompt,
                reply_markup=ForceReply(selective=True),
                protect_content=True,
                request_timeout=20,
            )
        ok = await game.delivered(session, c, sent.message_id)
        await session.commit()
        if not ok:
            await message.answer(
                "Il passaggio è scaduto durante la consegna: non inviare la descrizione."
            )
    except Exception as exc:  # noqa: BLE001 — retain the seen visit, release only this token
        await session.rollback()
        await game.release(session, c.game_id, c.token)
        await session.commit()
        log.warning("Telephone delivery failed game=%s error=%s", game_id, type(exc).__name__)
    await _refresh(message.bot, session, game_id)


@router.message(
    F.chat.type == "private", StateFilter(None), F.reply_to_message, F.text, ~F.text.startswith("/")
)
async def reply(message: Message, db_session: AsyncSession) -> None:
    if not settings.telephone_enabled:
        raise SkipHandler
    c = await game.reply_claim(
        db_session, message.from_user.id, message.reply_to_message.message_id
    )
    if c is None:
        await db_session.rollback()
        raise SkipHandler
    description = message.text.strip()
    if not 1 <= len(description) <= 150:
        await db_session.rollback()
        await message.answer("Usa da 1 a 150 caratteri e rispondi al messaggio del passaggio.")
        return
    await db_session.rollback()
    if not await _member(message.bot, message.from_user.id):
        await message.answer("Accesso al gruppo non verificato: nessuna immagine generata.")
        return
    view = await game.begin_generation(db_session, c, description)
    await db_session.commit()
    if view is None:
        await message.answer(
            "Descrizione già inviata o passaggio non più disponibile: nessuna nuova immagine generata."
        )
        return
    await _run_generation(message, db_session, c, view, description)


async def _run_generation(
    message: Message,
    db_session: AsyncSession,
    c: game.Claim,
    view: game.View,
    description: str,
) -> None:
    try:
        await message.answer(
            "🎨 Ricevuto! Creo l'immagine, poi libero la staffetta.", request_timeout=15
        )
        image = await image_service.generate(
            description, model=view.model, provider=view.provider, cap_microusd=view.cap
        )
        sent = await message.bot.send_photo(
            c.user_id,
            BufferedInputFile(image, filename="staffetta.png"),
            caption="🎨 Ecco il tuo passaggio! Non condividerlo prima del finale.",
            protect_content=True,
            request_timeout=20,
        )
        await game.complete(db_session, c, sent.photo[-1].file_id)
        await db_session.commit()
    except Exception as exc:  # noqa: BLE001 — no blind paid retry; reveal any completed prefix
        await db_session.rollback()
        new_scene = isinstance(exc, image_service.ImageError) and exc.allows_new_scene
        paused = (
            isinstance(exc, image_service.ImageError) and (exc.retryable or new_scene)
            and await game.pause_generation(db_session, c, new_scene=new_scene)
        )
        if not paused:
            await game.finish(db_session, c.game_id, "image_error")
        await db_session.commit()
        frames = traceback.extract_tb(exc.__traceback__)
        location = f"{frames[-1].name}:{frames[-1].lineno}" if frames else "unknown"
        log.warning(
            "Telephone generation stopped game=%s error=%s stage=%s kind=%s http_status=%s paused=%s location=%s",
            c.game_id,
            type(exc).__name__,
            getattr(exc, "stage", None),
            getattr(exc, "kind", None),
            getattr(exc, "http_status", None),
            paused,
            location,
        )
        if paused and new_scene:
            await message.answer(
                "✍️ Il servizio immagini ha rifiutato la richiesta. La staffetta è salva.\n"
                "Hai 2 minuti per rispondere al messaggio originale del turno con una scena diversa. "
                "Resta un solo tentativo: non riprovo in automatico."
            )
        elif paused:
            reason = (
                "Il provider immagini non ha risposto in tempo."
                if exc.kind == "timeout"
                else "Il servizio immagini ha avuto un problema temporaneo."
            )
            await message.answer(
                f"⏸️ {reason} La staffetta è salva.\n"
                f"Puoi confermare un solo altro tentativo (prenotazione massima ${view.cap / 1_000_000:.3f}), "
                "oppure lasciare il passaggio a un'altra persona. Tra 2 minuti torna libero. "
                "Non ho ritentato automaticamente.",
                reply_markup=_retry_keyboard(c.game_id),
            )
        elif isinstance(exc, ai_budget.AIBudgetError):
            await message.answer(
                "Il budget immagini è esaurito o non verificabile. Chiudo la staffetta conservando i passaggi già raccolti, senza altre chiamate a pagamento."
            )
        else:
            await message.answer(
                "Non sono riuscito a completare l'immagine. Chiudo la staffetta mostrando gli eventuali passaggi già raccolti, senza ritentare a pagamento."
            )
    await _refresh(message.bot, db_session, c.game_id)


@router.callback_query(
    TelephoneCb.filter(F.action.in_({"retry", "leave"})), F.message.chat.type == "private"
)
async def retry_control(
    callback: CallbackQuery,
    callback_data: TelephoneCb,
    state: FSMContext,
    db_session: AsyncSession,
) -> None:
    if not settings.telephone_enabled:
        await callback.answer("Azione non disponibile.")
        return
    await db_session.rollback()
    if await state.get_state():
        await callback.answer("Concludi prima l'altra operazione in corso.", show_alert=True)
        return
    if callback_data.action == "leave":
        ok = await game.abandon_retry(db_session, callback_data.game_id, callback.from_user.id)
        await db_session.commit()
        await callback.answer("Staffetta liberata." if ok else "Passaggio già ripreso o scaduto.")
        await _refresh(callback.bot, db_session, callback_data.game_id)
        return
    if not await _member(callback.bot, callback.from_user.id):
        await callback.answer("Accesso al gruppo non verificato.", show_alert=True)
        return
    result = await game.retry_generation(db_session, callback_data.game_id, callback.from_user.id)
    await db_session.commit()
    if result is None:
        await callback.answer("Tentativo già avviato, esaurito o scaduto.")
        return
    await callback.answer()
    c, view, description = result
    await _run_generation(callback.message, db_session, c, view, description)


async def _read_reveal(db_session: AsyncSession, game_id: int, step: int) -> game.View | None:
    if not 0 < game_id <= _MAX_GAME_ID or not 1 <= step <= game.STAGES:
        await db_session.rollback()
        return None
    try:
        view = await game.get_view(db_session, game_id)
    finally:
        await db_session.rollback()
    if (
        view is None or view.status != "finished" or view.anchor is None
        or not view.group_id or view.group_id != group_registry.get_group_id()
        or step > len(view.stages)
    ):
        return None
    return view


async def open_reveal(message: Message, db_session: AsyncSession, payload: str) -> None:
    """Read-only /start landing. Never claims a turn or touches private FSM state."""
    if not settings.telephone_enabled:
        await message.answer(_REVEAL_UNAVAILABLE)
        return
    if (
        message.chat.type != "private" or message.from_user is None
        or message.chat.id != message.from_user.id
    ):
        await db_session.rollback()
        return
    value = payload.removeprefix(REVEAL_LINK_PREFIX)
    game_id = int(value) if 0 < len(value) <= 10 and value.isascii() and value.isdecimal() else 0
    view = await _read_reveal(db_session, game_id, 1)
    if view is None or not await _member(message.bot, message.from_user.id):
        await message.answer(_REVEAL_UNAVAILABLE)
        return
    media, kb = _stage_photo(view, 1)
    try:
        await message.answer_photo(
            media.media, caption=media.caption, parse_mode="HTML", reply_markup=kb,
            protect_content=True, request_timeout=15,
        )
    except TelegramBadRequest:
        await message.answer(
            f"{media.caption}\n\nFoto non disponibile.",
            parse_mode="HTML", reply_markup=kb, protect_content=True,
        )


@router.callback_query(TelephoneCb.filter(F.action == "read"))
async def browse_reveal(
    callback: CallbackQuery, callback_data: TelephoneCb, db_session: AsyncSession,
) -> None:
    if not settings.telephone_enabled:
        await callback.answer("Azione non disponibile.")
        return
    message = callback.message
    if (
        not isinstance(message, Message) or message.chat.type != "private"
        or message.chat.id != callback.from_user.id or message.reply_markup is None
        or not any(
            button.callback_data == callback.data
            for row in message.reply_markup.inline_keyboard for button in row
        )
    ):
        await db_session.rollback()
        await callback.answer(_REVEAL_UNAVAILABLE)
        return
    view = await _read_reveal(db_session, callback_data.game_id, callback_data.stage)
    if view is None or not await _member(callback.bot, callback.from_user.id):
        await callback.answer(_REVEAL_UNAVAILABLE)
        return
    media, kb = _stage_photo(view, callback_data.stage)
    try:
        await _edit_photo(callback.bot, message.chat.id, message.message_id, media, kb)
    except TelegramAPIError:
        await callback.answer("Non riesco ad aprire questo passaggio.", show_alert=True)
    else:
        await callback.answer()


@router.callback_query(TelephoneCb.filter(F.action.in_({"view", "compare"})))
async def gallery(
    callback: CallbackQuery, callback_data: TelephoneCb, db_session: AsyncSession,
) -> None:
    """Old public buttons still work, but never move the shared card."""
    if not settings.telephone_enabled:
        await callback.answer("Azione non disponibile.")
        return
    view = await _read_reveal(db_session, callback_data.game_id, callback_data.stage)
    message = callback.message
    if (
        view is None or message is None or message.chat.id != view.group_id
        or message.message_id != view.anchor
        or (callback_data.action == "compare" and callback_data.stage not in (1, len(view.stages)))
    ):
        await callback.answer(_REVEAL_UNAVAILABLE)
        return
    link = await _reveal_link(callback.bot, view.id)
    if link:
        await callback.answer(url=link)
    else:
        await callback.answer(f"In privato: /start {REVEAL_LINK_PREFIX}{view.id}", show_alert=True)
