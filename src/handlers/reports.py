"""Private reports, independent of the games' FSM."""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timedelta

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.filters.command import CommandObject
from aiogram.types import CallbackQuery, ForceReply, Message
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from config_data.config import settings
from database.models import ModerationCase as Case, ModerationReport as Report
from filters.admin_filter import moderation_staff
from handlers.callbacks import ReportCb
from handlers.moderation_notifications import delete_copy, notify
from keyboards.moderation_kb import OUTCOME_TEXTS, case_button, keyboard, report_button as button
from services import group_registry, moderation_cases as mod, moderation_links, moderation_evidence, schedule_service

router = Router()
PROMPT = "Segnalazione riservata · "
_prompts: OrderedDict[tuple[int, int], tuple[str, str, int, datetime]] = OrderedDict()
INFO = (
    "Segnalazioni riservate\nIl pulsante urgente avvisa subito lo staff. "
    "Per un’urgenza usa anche il contatto umano.\n\n"
    "Il bot conosce il tuo ID. Solo chi prende il caso può chiedere una copia del testo. "
    "L’ultimo dettaglio sostituisce il precedente. Puoi ritirarlo dalla ricevuta.\n"
    "I riferimenti scadono 7 giorni dopo la chiusura o dopo 30 giorni se il caso resta aperto. "
    "Telegram può conservare messaggi e notifiche."
)


def prune_prompts() -> None:
    now = schedule_service.utcnow()
    for key, entry in list(_prompts.items()):
        if entry[3] <= now:
            _prompts.pop(key, None)


async def allowed(message: Message, session: AsyncSession) -> bool:
    await session.commit()
    if (message.chat.type == "private" and settings.moderation_configured
            and group_registry.get_group_id()
            and await group_registry.verify_current_member(message.bot, message.chat.id)):
        return True
    if message.chat.type == "private":
        await message.answer("Segnalazioni temporaneamente non disponibili.",
                             reply_markup=keyboard(contact=True))
    return False


async def prompt(message: Message, actor: int, kind: str, ref: str = "") -> None:
    sent = await message.answer(
        PROMPT + "rispondi qui con un link al messaggio o una breve descrizione "
        "(max 500 caratteri). Scrivi Annulla per uscire.",
        reply_markup=ForceReply(selective=True), protect_content=True,
    )
    _prompts[(actor, sent.message_id)] = (
        kind, ref, group_registry.get_group_id(), schedule_service.utcnow() + timedelta(minutes=10)
    )
    while len(_prompts) > 1024:
        _prompts.popitem(last=False)


async def show_entry(message: Message, db_session: AsyncSession, appeal: bool = False) -> None:
    if not await allowed(message, db_session):
        return
    if appeal:
        await message.answer(INFO, reply_markup=keyboard(contact=True), protect_content=True)
        await prompt(message, message.chat.id, "appeal")
        return
    await message.answer(INFO, protect_content=True, reply_markup=keyboard(
        [button("🚨 Ho bisogno di aiuto subito", "urgent")],
        [button("Segnala un messaggio", "episode")],
        [button("Messaggio già sparito", "missing")],
        [button("Contesta una rimozione", "appeal")],
        [button("Le mie segnalazioni", "mine")], contact=True,
    ))


def is_prompt_reply(message: Message) -> bool:
    reply = message.reply_to_message
    return bool(message.chat.type == "private" and reply and reply.from_user
                and message.bot and reply.from_user.id == message.bot.id
                and (reply.text or "").startswith(PROMPT))


@router.message(is_prompt_reply)
async def report_input(message: Message, db_session: AsyncSession) -> None:
    actor = message.chat.id
    reply = message.reply_to_message
    entry = _prompts.pop((actor, reply.message_id), None)
    if (entry is None or entry[2] != group_registry.get_group_id()
            or entry[3] <= schedule_service.utcnow()):
        await message.answer("Richiesta scaduta. Riapri /segnala.", reply_markup=keyboard(contact=True))
        return
    if (message.text or "").strip().casefold() == "annulla":
        await message.answer("Richiesta annullata.")
        return
    if not await allowed(message, db_session):
        return
    kind, ref, group, _ = entry
    text = message.text or ""
    if not text.strip() or len(text) > 500 or message.forward_origin:
        await message.answer("Serve un testo breve, senza inoltri o allegati.")
        await prompt(message, actor, kind, ref)
        return
    text = text.strip()
    link = moderation_links.parse_link(text, group)
    if link is None and text.startswith("https://t.me/"):
        try:
            chat = await message.bot.get_chat(group, request_timeout=5)
            if group == group_registry.get_group_id():
                link = moderation_links.parse_link(text, group, chat.username)
        except Exception:
            pass
    if group != group_registry.get_group_id():
        await message.answer("Gruppo cambiato. Riapri /segnala.", reply_markup=keyboard(contact=True))
        return
    if link is None and text.lower().startswith(("http://", "https://")):
        await message.answer("Link non verificabile. Inserisci una breve descrizione.")
        await prompt(message, actor, kind, ref)
        return
    # The message ID is canonical; a supplied topic is not independently verified.
    msg_id = link[0] if link else None
    author_id, recent_join, episode_at = moderation_evidence.author(group, msg_id)
    private_id = None if link else message.message_id
    copy_to = copy_id = None
    if kind == "details":
        report = await mod.own_report(db_session, group, actor, ref)
        if report is None:
            await db_session.commit()
            await message.answer("Segnalazione scaduta.", reply_markup=keyboard(contact=True))
            return
        case = await mod.get_case(db_session, group, report.case_id)
        if private_id:
            copy_to, copy_id = report.copied_to, report.copied_message_id
            report.copied_to = report.copied_message_id = None
        if case is not None:
            await mod.add_details(db_session, case, report, private_id, msg_id, author_id, recent_join, episode_at)
    else:
        report = await mod.submit(db_session, group, actor, f"message:{message.message_id}",
                                  kind=kind, message_id=msg_id,
                                  private_message_id=private_id, author_id=author_id, recent_join=recent_join, episode_at=episode_at)
    await db_session.commit()
    if copy_to and copy_id:
        await delete_copy(message.bot, copy_to, copy_id)
    if report is None:
        await message.answer("Limite temporaneo raggiunto. Usa il contatto umano.",
                             reply_markup=keyboard(contact=True))
        return
    await receipt(message, db_session, report, announce=True)


@router.message(CommandStart(deep_link=True, magic=F.args.in_({"segnala", "ricorso"})),
                F.chat.type == "private")
async def report_start(message: Message, command: CommandObject, db_session: AsyncSession) -> None:
    await show_entry(message, db_session, appeal=command.args == "ricorso")


@router.message(Command("guidamod"), F.chat.type == "private")
async def cmd_guide(message: Message, db_session: AsyncSession) -> None:
    await db_session.commit()
    if not settings.moderation_configured:
        await message.answer("La moderazione privata non è attiva.")
        return
    if not message.from_user or not await moderation_staff(message.bot, message.from_user.id):
        await message.answer("La guida è riservata ai moderatori abilitati. Per segnalare usa /segnala.")
        return
    lines = [
        "🛡 <b>Come gestire una segnalazione</b>",
        "1. Tocca <b>Apri coda</b> e poi <b>Prendi</b>. Parti dai casi 🔴.",
        "2. Leggi l’originale o i dettagli riservati. Se sei coinvolto, tocca <b>Cedi il caso</b>.",
        "3. Ti manca qualcosa? Tocca <b>Rispondi → Chiedi dettagli</b>.",
        "4. Tocca <b>Chiudi</b> e scegli l’esito. Alduino lo invia in privato a chi ha segnalato.",
    ]
    if settings.case_actions:
        lines.append("Per intervenire, apri l’originale entro un’ora dal messaggio. Tocca "
                     "<b>Ho verificato l’originale</b>, scegli l’azione e conferma entro 60 secondi.")
        lines.append("<b>Ban</b> · Cancella anche i messaggi dell’utente. Avvisa un secondo moderatore. "
                     "Ha 5 minuti per aprire <b>Apri coda → Colleghi → Valuta ban</b>, "
                     "controllare l’originale e confermare.")
        lines.append("Limiti per tutto lo staff · 3 tentativi al minuto, 10 all’ora, di cui un solo ban.")
    else:
        lines.append("Se serve una sanzione, applicala direttamente su Telegram.")
    await message.answer("\n\n".join(lines), protect_content=True,
                         reply_markup=keyboard([case_button("Apri coda", "queue")]))


@router.message(Command("segnala"))
async def cmd_report(message: Message, db_session: AsyncSession) -> None:
    if message.chat.type == "private":
        await show_entry(message, db_session)


async def receipt(message: Message, session: AsyncSession, report: Report, *, announce: bool = False) -> None:
    ref = report.ref
    try:
        case = await mod.get_case(session, group_registry.get_group_id(), report.case_id)
        if case is None:
            await session.commit()
            return
        if announce:
            await notify(message.bot, session, case)
    except SQLAlchemyError:
        await session.rollback()
        await message.answer(f"Segnalazione {ref[:8]} registrata. Avviso non confermato.",
                             reply_markup=keyboard([button("Stato", "status", ref)], contact=True),
                             protect_content=True)
        return
    text = f"Segnalazione {report.ref[:8]} · "
    text += {"open": "Registrata", "claimed": "Presa in carico", "closed": "Chiusa"}[case.status]
    if case.notified_id and case.status == "open":
        text += "\nAvviso consegnato a Telegram."
    elif case.status == "open":
        text += "\nAvviso non confermato. Usa il contatto umano se hai bisogno di aiuto."
    if case.status == "closed":
        text += "\n" + OUTCOME_TEXTS.get(case.outcome, "Verifica conclusa.")
    rows = [
        [button("Riapri con nuovi elementi" if case.status == "closed" else "Aggiungi dettagli",
                "details", report.ref)],
        [button("Stato", "status", report.ref), button("Ritira", "withdraw", report.ref)],
        [button("Solo esito ✓" if report.only_outcome else "Solo esito", "only", report.ref)],
    ]
    if case.kind == "episode":
        rows[-1].insert(0, button("Riguarda me ✓" if report.about_me else "Riguarda me", "me", report.ref))
    await session.commit()
    await message.answer(text, reply_markup=keyboard(*rows, contact=True), protect_content=True)


@router.callback_query(ReportCb.filter())
async def report_callback(callback: CallbackQuery, callback_data: ReportCb,
                          db_session: AsyncSession) -> None:
    message = callback.message
    actor = callback.from_user.id
    if not isinstance(message, Message) or message.chat.id != actor or message.chat.type != "private":
        await callback.answer("Apri Alduino in privato.", show_alert=True)
        return
    await callback.answer()
    if not await allowed(message, db_session):
        return
    action, ref = callback_data.action, callback_data.ref
    group = group_registry.get_group_id()
    if action in ("episode", "missing", "appeal"):
        await prompt(message, actor, "episode" if action == "missing" else action)
        return
    if action == "urgent":
        report = await mod.submit(db_session, group, actor, f"urgent:{message.message_id}", urgent=True)
        await db_session.commit()
        if report is None:
            await message.answer("Richiesta non disponibile. Riapri /segnala.",
                                 reply_markup=keyboard(contact=True))
            return
        await receipt(message, db_session, report, announce=True)
        return
    if action == "mine":
        rows = list(await db_session.scalars(select(Report).join(Case).where(
            Report.reporter_id == actor, Case.group_id == group, mod.retained()
        ).order_by(Report.id.desc()).limit(25)))
        await db_session.commit()
        await message.answer("Le tue segnalazioni", protect_content=True, reply_markup=keyboard(
            *[[button(f"Segnalazione {r.ref[:8]}", "status", r.ref)] for r in rows], contact=True
        ))
        return
    report = await mod.own_report(db_session, group, actor, ref)
    if report is None:
        await db_session.commit()
        await message.answer("Segnalazione scaduta o non disponibile.", reply_markup=keyboard(contact=True))
        return
    if action == "details":
        await db_session.commit()
        await prompt(message, actor, "details", ref)
        return
    if action == "withdraw":
        # Remove the controllable staff copy, if any, after committing redaction.
        copy_to, copy_id = report.copied_to, report.copied_message_id
        await mod.withdraw(db_session, report)
        await db_session.commit()
        if copy_to and copy_id:
            await delete_copy(message.bot, copy_to, copy_id)
        await message.answer("Contributo ritirato.", reply_markup=keyboard(contact=True))
        return
    if action == "me":
        report.about_me = not report.about_me
        report.affected_confirmed = False
    elif action == "only":
        report.only_outcome = not report.only_outcome
    elif action != "status":
        await db_session.commit()
        return
    await db_session.commit()
    await receipt(message, db_session, report)
