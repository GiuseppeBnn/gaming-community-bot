"""
General-purpose handlers: /start (with deep-link dispatch), /profilo, /help.

Deep-link payloads routed through /start:
  create_bet            → opens the bet-creation FSM in private chat
  create_poll           → opens the poll-creation FSM in private chat (admin only)
  manage_quiz/guess/sound/twentyq → admin management list of that event type
  bet_custom_<e>_<o>   → opens the custom-amount FSM for event <e>, option <o>
  bet_<event_id>        → opens event detail in private chat
  guess_<id> / sound_<id> → plays a Guess The Game / Sound Quest round in private
  help                  → shows the help message
  spiega_<cmd>          → shows the per-command manual (carried from the group button)
  shop_<group_id>       → opens the Locanda (shop) catalog for the given group
  backup / esporta      → runs the chat archive / state export (admin only)

Every admin entry point re-checks ``is_admin`` here: this router is public, so the
deep-link landing must not trust that the caller passed the originating command's
admin filter (a non-admin could craft the ?start=… link directly).
"""

import logging
import re

from aiogram import Router
from aiogram.enums import ChatType
from aiogram.filters import CommandStart
from aiogram.filters.command import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from config_data.config import settings
from database.models import User
from filters.admin_filter import is_admin as is_bot_admin
from handlers._privacy import redirect_to_private
from handlers.help_content import normalize, render_command_or_hint, render_legend
from handlers.onboarding import show_rules_prompt
from services import consumable_service
from utils import cooldown
from utils.profile_view import profile_text
from utils.static_reply import reply_static
from utils.text import esc

router = Router()

log = logging.getLogger(__name__)

#: Response for a callback that no router claimed. Short enough for a toast.
_UNHANDLED_CALLBACK = "Questo bottone non è più valido."


async def _show_help(message: Message, is_admin: bool) -> None:
    # The legend lives in help_content (single source of truth shared with
    # /spiega_comando), so the two never drift apart.
    await message.answer(render_legend(is_admin))


async def _ensure_welcome_trophy(message: Message, db_session: AsyncSession) -> None:
    """Grant the «first_steps» welcome trophy if the caller is using the bot but
    somehow never got it (see cmd_start for why an admin can miss it). Idempotent:
    ``award_badge`` returns ``is_new=False`` for anyone who already owns it, so this
    only ever affects the few users who slipped through. Announced like every trophy."""
    from database.models import Badge
    from handlers._trophy_announce import announce_trophies
    from services import badge_service

    _ub, is_new = await badge_service.award_badge(
        db_session, message.from_user.id, badge_service.BADGE_FIRST_STEPS
    )
    if not is_new:
        return
    await db_session.commit()
    badge = (
        await db_session.execute(
            select(Badge).where(Badge.slug == badge_service.BADGE_FIRST_STEPS)
        )
    ).scalar_one_or_none()
    if badge is not None:
        await announce_trophies(message.bot, db_session, message.from_user.id, [badge])


@router.message(CommandStart())
async def cmd_start(
    message: Message,
    command: CommandObject,
    state: FSMContext,
    db_session: AsyncSession,
) -> None:
    result = await db_session.execute(
        select(User).where(User.tg_id == message.from_user.id)
    )
    user = result.scalar_one_or_none()

    if user is None or not user.onboarding_completed:
        # Group admins/owner are recognized via Telegram, not via the private
        # onboarding flow. Don't trap them behind the rules gate when they
        # switch to private for an admin entry point (e.g. ?start=create_trivianerd):
        # otherwise the admin recognition further down is never reached.
        if not await is_bot_admin(message.bot, message.from_user.id):
            # Rules acceptance is strictly personal and must happen in PRIVATE.
            # In a group the accept button is a single shared message that any
            # other member could tap, completing THEIR onboarding (and grabbing
            # the welcome trophy) in place of the user who ran /start. So in the
            # group we only hand out a deep-link; the rules prompt is shown in
            # private, where the "onboarding" payload re-enters this same gate.
            if message.chat.type != ChatType.PRIVATE:
                await redirect_to_private(
                    message,
                    "onboarding",
                    button_text="🎮 Accetta le regole in privato",
                    notice="🎮 Per entrare nell'Arena leggi e accetta le regole "
                    "qui con me in privato.",
                )
            else:
                await show_rules_prompt(message)
            return

    # Welcome-trophy backfill (idempotent): reaching here means the caller is using
    # the bot and has cleared the onboarding gate — either they completed onboarding
    # (and normally already have the trophy) or they are a Telegram-recognized admin
    # who bypasses the rules-acceptance flow, which is the only place «first_steps» is
    # granted. Without this, such an admin never gets it. No-op for anyone who has it.
    await _ensure_welcome_trophy(message, db_session)

    payload = command.args or ""

    # A private game is not a modal dialog: following a new /start link releases
    # the old answer mode, without resetting the DB-backed clock or attempts.
    # Other FSMs (e.g. admin drafts) retain their existing interruption policy.
    if message.chat.type == ChatType.PRIVATE:
        from handlers.guess.play import leave_answering
        await leave_answering(message, state)

    if payload.startswith("offri_"):
        from handlers.tavern import start_offer_private
        await start_offer_private(message, db_session, payload[6:])
        return

    if payload.startswith("telefono_") and payload[9:].isdigit():
        from handlers.telephone import join
        await join(message, state, db_session, int(payload[9:]))
        return

    # Deep-link: admin (admin tools dashboard)
    if payload == "admin":
        if await is_bot_admin(message.bot, message.from_user.id):
            from handlers.admin_dashboard import show_dashboard_home
            await show_dashboard_home(message, db_session)
        else:
            await message.answer("⛔ Accesso non autorizzato.")
        return

    # Deep-link: eventi (admin events hub)
    if payload == "eventi":
        if await is_bot_admin(message.bot, message.from_user.id):
            from handlers.events import show_hub
            await show_hub(message)
        else:
            await message.answer("⛔ Accesso non autorizzato.")
        return

    # Deep-link: manage_<type> — the admin management
    # list of that event type. This is where /trivianerd, /guessTheGame and /soundQuest
    # send an admin from the group: straight to the type's own list, not the whole
    # /admin dashboard.
    if payload == "manage_twentyq":
        if await is_bot_admin(message.bot, message.from_user.id):
            from handlers.twenty_questions import cmd_gestisci_gioco_alduino
            await cmd_gestisci_gioco_alduino(message, db_session)
        else:
            await message.answer("⛔ Accesso non autorizzato.")
        return

    # Keep historical links valid; new producers use the Trivia Nerd spelling.
    if payload in ("manage_trivianerd", "manage_quiz", "manage_guess", "manage_sound"):
        if await is_bot_admin(message.bot, message.from_user.id):
            if payload in ("manage_trivianerd", "manage_quiz"):
                from handlers.event_types.quiz_type import QuizType
                await QuizType().render_list(message, db_session)
            else:
                from handlers.event_types.guess_type import GuessType
                await GuessType("guess" if payload == "manage_guess" else "sound").render_list(
                    message, db_session
                )
        else:
            await message.answer("⛔ Accesso non autorizzato.")
        return

    # New creation links plus historical invitations; both recheck admin rights.
    if payload in ("create_trivianerd", "create_quiz"):
        if await is_bot_admin(message.bot, message.from_user.id):
            from handlers.quiz import start_quiz_creation
            await start_quiz_creation(message, state)
        else:
            await message.answer("⛔ Accesso non autorizzato.")
        return

    # New invitations use trivianerd_<id>; legacy quiz_<id> stays resumable.
    for prefix in ("trivianerd_", "quiz_"):
        value = payload[len(prefix):]
        if payload.startswith(prefix) and value.isascii() and value.isdecimal():
            from handlers.quiz import start_quiz_session
            await start_quiz_session(message, db_session, int(value))
            return

    # Deep-link: guess_<id> / sound_<id> (play a running round in private).
    # Public by design: any group member plays, so unlike the admin landings
    # there is no is_admin re-check here to forget.
    for kind in ("guess", "sound"):
        prefix = f"{kind}_"
        if payload.startswith(prefix) and payload[len(prefix):].isdigit():
            from handlers.guess import start_guess_session
            await start_guess_session(
                message, db_session, state, int(payload[len(prefix):])
            )
            return

    # Deep-link: create_poll (admin poll creation FSM, redirected from the group)
    if payload == "create_poll":
        if await is_bot_admin(message.bot, message.from_user.id):
            from handlers.events import start_poll_creation
            await start_poll_creation(message, state)
        else:
            await message.answer("⛔ Accesso non autorizzato.")
        return

    # Deep-link: programmati (admin-only list, never publish task details in group)
    if payload == "programmati":
        if await is_bot_admin(message.bot, message.from_user.id):
            from handlers.schedule import cmd_programmati
            await cmd_programmati(message, db_session)
        else:
            await message.answer("⛔ Accesso non autorizzato.")
        return

    # Deep-link: programma (admin scheduling FSM)
    if payload == "programma":
        if await is_bot_admin(message.bot, message.from_user.id):
            from handlers.schedule import start_schedule_flow
            await start_schedule_flow(message, state)
        else:
            await message.answer("⛔ Accesso non autorizzato.")
        return

    # Deep-link: manage_bets (admin panel shortcut from group button)
    if payload == "manage_bets":
        if await is_bot_admin(message.bot, message.from_user.id):
            from handlers.admin_betting import _show_event_list
            await _show_event_list(message, db_session)
        else:
            await message.answer("⛔ Accesso non autorizzato.")
        return

    # Deep-link: help
    if payload == "help":
        await _show_help(message, await is_bot_admin(message.bot, message.from_user.id))
        return

    # Deep-link: spiega_<cmd> (per-command manual, carried from the group button)
    if payload.startswith("spiega_"):
        cmd = payload[len("spiega_"):]
        admin = await is_bot_admin(message.bot, message.from_user.id)
        await message.answer(render_command_or_hint(cmd, admin))
        return

    # Deep-link: shop_<group_id>
    if payload.startswith("shop_") and payload[5:].lstrip("-").isdigit():
        group_id = int(payload[5:])
        from handlers.shop import start_shop_private
        await start_shop_private(message, state, group_id, db_session)
        return

    # Deep-links for personal data redirected from the group (privacy).
    if payload in ("saldo", "daily"):
        from handlers.economy import show_saldo
        await show_saldo(message, db_session)
        return
    if payload == "storico":
        from handlers.economy import show_storico
        await show_storico(message, db_session)
        return
    if payload == "profilo":
        await show_profilo(message, db_session)
        return
    if payload in ("trofei", "traguardi"):
        from handlers.badges import show_traguardi
        await show_traguardi(message, db_session)
        return
    if payload == "classifiche":
        from handlers.leaderboard import show_board_private
        await show_board_private(message, db_session)
        return
    if payload == "scommesse":
        from handlers.betting import show_events_private
        await show_events_private(message, db_session, state)
        return

    # Deep-links: admin backup / state export (redirected from the group)
    if payload in ("backup", "esporta"):
        if await is_bot_admin(message.bot, message.from_user.id):
            from handlers.backup import run_backup_now, run_export_now
            if payload == "backup":
                await run_backup_now(message, db_session)
            else:
                await run_export_now(message, db_session)
        else:
            await message.answer("⛔ Accesso non autorizzato.")
        return

    # Deep-link: create_bet
    if payload == "create_bet":
        from handlers.betting import start_bet_creation
        await start_bet_creation(message, state)
        return

    # Deep-link: bet_custom_<event_id>_<option_id>
    if payload.startswith("bet_custom_"):
        parts = payload.split("_")
        if len(parts) == 4 and parts[2].isdigit() and parts[3].isdigit():
            from handlers.betting import start_custom_amount
            await start_custom_amount(message, state, int(parts[2]), int(parts[3]))
        else:
            await message.answer("⚠️ Link non valido.")
        return

    # Deep-link: bet_<event_id>
    if payload.startswith("bet_"):
        tail = payload[4:]
        if tail.isdigit():
            from handlers.betting import start_bet_view
            await start_bet_view(message, db_session, int(tail), state)
        else:
            await message.answer("⚠️ Link non valido.")
        return

    # Default: main menu
    name = esc(message.from_user.first_name)
    username_str = f" (@{esc(message.from_user.username)})" if message.from_user.username else ""
    await message.answer(
        f"🎮 <b>Bentornato, {name}{username_str}!</b>\n\n"
        f"/profilo — Il tuo profilo\n"
        f"/saldo — Saldo residuo\n"
        f"/daily — Premio giornaliero\n"
        f"/scommesse — Scommesse aperte\n"
        f"/trofei — I tuoi trofei\n"
        f"/help — Tutti i comandi"
    )


@router.message(Command("profilo"))
async def cmd_profilo(message: Message, db_session: AsyncSession) -> None:
    # Public command: answers in the group too (no longer redirected to private).
    # Light anti-flood cooldown; the reply itself is deduplicated per user+command.
    if not await cooldown.ready(message, "profilo", settings.command_cooldown_seconds):
        return
    await show_profilo(message, db_session)


async def show_profilo(message: Message, db_session: AsyncSession) -> None:
    """Render the caller's own profile. Public: works in the group (one live reply
    per user via static_reply) and in private. Never shows the Telegram ID — that
    stays exclusive to the admin /info dossier."""
    result = await db_session.execute(
        select(User)
        .where(User.tg_id == message.from_user.id)
        .options(
            selectinload(User.wallet),
            selectinload(User.badges),
        )
    )
    user = result.scalar_one_or_none()

    if user is None or user.wallet is None:
        await message.answer("⚠️ Profilo non trovato. Usa /start per registrarti.")
        return

    # Pantry preview: the first few consumables, compact (e.g. "🍕 ×3 · 🐉 ×1").
    pantry = await consumable_service.inventory(db_session, user.tg_id)
    await reply_static(
        message,
        profile_text(user, pantry),
        "profilo",
    )


# /comandi is the canonical name; /help is kept as a hidden back-compat alias.
@router.message(Command("comandi", "help"))
async def cmd_help(message: Message) -> None:
    if message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        if not await cooldown.ready(message, "comandi", settings.command_cooldown_seconds):
            return
        bot_info = await message.bot.get_me()
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[
                InlineKeyboardButton(
                    text="📖 Apri la guida in privato",
                    url=f"https://t.me/{bot_info.username}?start=help",
                )
            ]]
        )
        # Anti-flood: keep a single live "open the guide" button per user.
        await reply_static(
            message,
            "ℹ️ Clicca per vedere tutti i comandi disponibili.",
            "comandi",
            reply_markup=kb,
        )
        return

    await _show_help(message, await is_bot_admin(message.bot, message.from_user.id))


@router.message(Command("spiega_comando"))
async def cmd_spiega_comando(message: Message, command: CommandObject) -> None:
    # Detailed per-command manual — private only (keeps the group uncluttered and
    # never reveals the admin command set there).
    arg = (command.args or "").strip()
    # From the group, carry the command name through the deep-link so the landing
    # shows its explanation (not the generic /start menu). The payload charset is
    # [a-z0-9_] ⊂ Telegram's allowed [A-Za-z0-9_-]; unknown/empty → general guide.
    norm = normalize(arg)
    payload = f"spiega_{norm}" if arg and re.fullmatch(r"[a-z0-9_]+", norm) else "help"
    if await redirect_to_private(
        message, payload, "📖 Apri la guida",
        notice="📖 La guida dettagliata si apre in chat privata.",
    ):
        return
    if not await cooldown.guard(message, "spiega", settings.command_cooldown_seconds):
        return

    if not arg:
        await message.answer(
            "📘 <b>Spiega comando</b>\n\n"
            "Uso: <code>/spiega_comando &lt;comando&gt;</code>\n"
            "Esempio: <code>/spiega_comando daily</code>.\n\n"
            "Per l'elenco completo usa /comandi."
        )
        return

    is_admin = await is_bot_admin(message.bot, message.from_user.id)
    await message.answer(render_command_or_hint(arg, is_admin))


@router.callback_query()
async def cb_unhandled(callback: CallbackQuery) -> None:
    """Answer any callback no router claimed, instead of leaving the spinner up.

    `common.router` is last (`handlers/__init__.py`), so nothing that another
    router wanted can reach here. Two cases do: a button from a keyboard older
    than the current deploy — normal, and the user deserves a reply — and a
    handler that stopped matching by mistake, which would otherwise be silent
    forever. Hence the WARNING: it reaches the admins through utils.alerts
    (STEERING §26), so a button that quietly stops working reports itself.

    Keep the warning fixed for deduplication. Callback data can include user
    IDs and arbitrary input that must stay out of logs and admin alerts.
    """
    from handlers.callbacks import ModCaseCb, ReportCb
    if not (callback.data or "").startswith((f"{ModCaseCb.__prefix__}:", f"{ReportCb.__prefix__}:")):
        log.warning("Unhandled callback")
    await callback.answer(_UNHANDLED_CALLBACK)
