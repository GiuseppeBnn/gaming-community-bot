"""Private staff queue. Case state is re-read for every button press."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import CallbackQuery, CopyTextButton, InlineKeyboardButton, Message
from sqlalchemy.ext.asyncio import AsyncSession

from config_data.config import settings
from database.models import ModerationCase as Case, ModerationReport as Report
from filters.admin_filter import IsAdminCallbackFilter, IsAdminFilter, moderation_staff, lost_moderation_role
from handlers.callbacks import ModCaseCb
from handlers.moderation_notifications import delete_copy
from keyboards.moderation_kb import OUTCOME_TEXTS, case_button as button, keyboard, report_button
from services import group_registry, moderation_drafts, moderation_links, schedule_service
from services import moderation_actions as actions, moderation_cases as mod

router = Router()
router.message.filter(F.chat.type == "private", IsAdminFilter())
router.callback_query.filter(F.data.startswith(f"{ModCaseCb.__prefix__}:"), IsAdminCallbackFilter())
TABS = {"open": "Da prendere", "mine": "Miei", "team": "Colleghi", "closed": "Chiusi"}
OUTCOMES = {
    "confirmed": "Confermato", "no_violation": "Nessuna violazione",
    "insufficient": "Elementi insufficienti", "filter": "Filtro da rivedere",
}
REPLIES = {"ack": "Presa in carico", "clarify": "Chiedi dettagli", "done": "Esito",
           "respect": "Richiamo al rispetto", "public": "Promemoria pubblico", "calm": "Calma la discussione"}


@dataclass(frozen=True)
class Preview:
    token: str
    intent: str
    expires: datetime
    text: str = ""
    recipient: str = ""


_previews: OrderedDict[tuple[int, str, int], Preview] = OrderedDict()
_draft_times: OrderedDict[int, datetime] = OrderedDict()
_draft_running: set[str] = set()
BAN_WARNING = "Telegram rimuove anche i messaggi del membro. Lo sblocco non li ripristina."


def staff_role(actor: int | None) -> str:
    if actor in settings.moderator_ids:
        index = settings.moderator_ids.index(actor)
        return ("Referente", "Sostituto")[index] if index < 2 else f"Staff {index + 1}"
    return "Collega"


def remember(cache, key, value):
    cache[key] = value
    while len(cache) > 1024:
        cache.popitem(last=False)


def prune_ui() -> None:
    now = schedule_service.utcnow()
    for key, preview in list(_previews.items()):
        if preview.expires <= now:
            del _previews[key]
    for actor, expiry in list(_draft_times.items()):
        if expiry <= now:
            del _draft_times[actor]


def take(token: str, owner: tuple[int, str, int]) -> Preview | None:
    preview = _previews.get(owner)
    if preview and preview.token == token and preview.expires > schedule_service.utcnow():
        return _previews.pop(owner)
    return None


def ban_request(case: Case) -> Preview | None:
    preview = _previews.get((case.assignee, case.ref, case.version))
    if (preview and preview.intent == "approve_ban" and preview.expires > schedule_service.utcnow()
            and "ban" in actions.available(case)):
        return preview
    return None


async def render(callback: CallbackQuery, text: str, *rows: list[InlineKeyboardButton]) -> None:
    markup = keyboard(*rows)
    if (callback.message.text or "").startswith("⚙️ Dashboard Admin"):
        await callback.message.answer(text, reply_markup=markup, parse_mode=None,
                                      disable_web_page_preview=True, protect_content=True)
    elif callback.message.text != text or callback.message.reply_markup != markup:
        await callback.message.edit_text(text, reply_markup=markup,
                                         parse_mode=None, disable_web_page_preview=True)


async def queue(callback: CallbackQuery, session: AsyncSession, tab: str = "open", page: int = 0) -> None:
    actor, group = callback.from_user.id, group_registry.get_group_id()
    if tab not in TABS or not 0 <= page <= 10000:
        tab, page = "open", 0
    cases = await mod.inbox(session, group, actor, tab, page)
    tabs = [button(("✓ " if key == tab else "") + label, "queue", arg=key)
            for key, label in TABS.items()]
    rows = [tabs[:2], tabs[2:]]
    for case in cases[:5]:
        label = "Ricorso" if case.kind == "appeal" else "Segnalazione"
        if tab == "team":
            label = "Valuta ban" if ban_request(case) else staff_role(case.assignee)
        elif tab == "closed":
            label = OUTCOMES.get(case.outcome, label)
        verb = "Prendi " if tab == "open" else ""
        title = f"{'🔴 ' if case.urgent else ''}{verb}#{case.id} · {label}"
        rows.append([button(title, "claim" if tab == "open" else "view", case.ref, case.version)])
    nav = []
    if page:
        nav.append(button("⬅", "queue", version=page - 1, arg=tab))
    if len(cases) > 5:
        nav.append(button("➡", "queue", version=page + 1, arg=tab))
    if nav:
        rows.append(nav)
    text = f"🛡 Moderazione · {TABS[tab]}\nGuida rapida → /guidamod"
    if not cases:
        text += "\nNessun caso in questa pagina." if page else "\nNessun caso in questa sezione."
    reviews = await mod.filter_reviews(session, group)
    if reviews:
        text += f"\nRicorsi: {reviews} filtri da rivedere in 7 giorni. Apri /impostazioni di Group Help."
    if await mod.ingress_signal(session, group):
        rows.append([button("Verifica ingressi", "joins")])
    if len(settings.moderator_ids) < 2:
        text += "\nCopertura ridotta: manca un sostituto."
    await session.commit()
    await render(callback, text, *rows)


def contribution_nav(case: Case, offset: int, total: int, *, recipients: bool = False):
    return [button(label, "preview" if recipients else "more", case.ref, case.version,
                   f"clarify.p{start}" if recipients else str(start))
            for label, start in (("← Precedenti", offset - 5), ("Altri contributi →", offset + 5))
            if 0 <= start < total]


def detail_rows(case: Case, items: list[Report], offset: int) -> list[list[InlineKeyboardButton]]:
    rows = []

    def action(label: str, verb: str, arg: str):
        return button(label, verb, case.ref, case.version, arg)

    if case.message_id and not (case.original_unavailable or case.removed):
        rows.append([InlineKeyboardButton(text="Apri originale ↗",
            url=moderation_links.canonical_link(case.group_id, case.message_id))])
    if not 0 <= offset < len(items):
        offset = 0
    for i, item in enumerate(items[offset:offset + 5], offset + 1):
        if item.private_message_id:
            rows.append([action(f"Dettagli riservati · {i}", "detail", item.ref)])
        if item.about_me and not item.affected_confirmed and case.kind == "episode" and not case.pending_action:
            rows.append([action(f"Conferma persona colpita · {i}", "affected", item.ref)])
    if len(items) > 5:
        rows.append(contribution_nav(case, offset, len(items)))
    return rows


def reply_status(items: list[Report]) -> str:
    if any(item.reply_pending for item in items):
        return "\nConsegna della risposta incerta. Verifica prima di riprovare."
    attempted = [item for item in items if item.last_reply]
    if not attempted:
        return ""
    sent = sum(item.reply_sent for item in attempted)
    return f"\nRisposte consegnate a Telegram: {sent} su {len(attempted)}"


async def owned_sheet(session: AsyncSession, case: Case, items: list[Report], offset: int):
    def action(label: str, verb: str, arg: str = ""):
        return button(label, verb, case.ref, case.version, arg)

    text = f" · In carico a te\nSegnalazioni attive: {len(items)}"
    if case.kind == "episode":
        text += "\nAutore identificato" if case.author_id else "\nAutore non verificabile"
        same_author, same_person = await mod.signals(session, case)
        if same_author:
            text += f"\nStesso account · {same_author} episodi confermati in 7 giorni"
        if same_person:
            text += f"\n{same_person} episodi della stessa persona colpita in 7 giorni"
    if case.duplicate:
        text += "\nPossibile duplicato: verificare in coda."
    rows = detail_rows(case, items, offset)
    if case.pending_action:
        text += "\nDa verificare su Telegram · " + case.pending_action
        if case.pending_at and schedule_service.utcnow() - case.pending_at >= timedelta(minutes=2):
            rows.append([action("Esito positivo verificato", "reconcile", "yes")])
            rows.append([action("Esito negativo verificato", "reconcile", "no")])
    else:
        if request := ban_request(case):
            text += (f"\nBan in attesa. Avvisa un collega di aprire /guidamod → Apri coda → "
                     f"Colleghi → #{case.id} entro 5 minuti. Nessun ban automatico.")
            rows.append([action("Annulla richiesta di ban", "cancel_action", request.token)])
        elif actions.available(case):
            rows.append([action("Ho verificato l’originale", "verified")])
            rows.append([action("Originale non disponibile", "missing")])
        elif case.author_id and not (case.original_unavailable or case.removed):
            text += "\nInterventi non disponibili. Serve un originale recente verificabile e un autore idoneo."
        if actions.can_rectify(case):
            rows.append([action("Rettifica warn", "rectify")])
        if case.discipline:
            text += "\nIntervento · " + ("Warn rettificato" if case.warning_revoked else actions.ACTIONS[case.discipline])
        if case.removed:
            text += "\nOriginale eliminato"
        text += reply_status(items)
        rows.append([action("Rispondi", "reply"), action("Chiudi", "close")])
    return text, rows


async def sheet(callback: CallbackQuery, session: AsyncSession, case: Case, offset: int = 0) -> None:
    actor = callback.from_user.id
    items = await mod.reports(session, case) if case.assignee == actor else []
    age = max(0, int((schedule_service.utcnow() - case.created_at).total_seconds() // 60))
    text = f"{'🔴 Urgente · ' if case.urgent else ''}#{case.id} · da {age} min"
    text += f"\n{'Ricorso' if case.kind == 'appeal' else 'Episodio'}"
    rows = []
    if case.status == "open":
        text += "\nDa prendere in carico"
        rows.append([button("Prendi in carico", "claim", case.ref, case.version)])
    elif case.status == "closed":
        text += "\nChiusa · " + OUTCOMES.get(case.outcome, "")
        if any(item.outcome_pending for item in items):
            text += "\nConsegna di un esito da verificare."
        upcoming = await mod.inbox(session, case.group_id, actor)
        if upcoming:
            first = upcoming[0]
            rows.append([button(f"Prendi prossimo · #{first.id}", "claim", first.ref, first.version)])
        rows.append([button("Riapri", "reopen", case.ref, case.version)])
        if case.assignee == actor and any(not item.outcome_sent and not item.outcome_pending for item in items):
            rows.append([button("Riprova consegna esito", "retry_outcome", case.ref, case.version)])
    elif case.assignee != actor:
        text += f"\nGià in carico a un collega ({staff_role(case.assignee)})"
        if request := ban_request(case):
            text += f"\nBan permanente per l’utente {case.author_id}. {BAN_WARNING}\nControlla l’originale prima di approvare."
            rows = detail_rows(case, [], 0)
            rows.append([button("Ho verificato · confermo il ban", "approve_ban", case.ref, case.version, request.token)])
    else:
        summary, rows = await owned_sheet(session, case, items, offset)
        text += summary
    nav = [button("Coda", "queue")]
    if case.status == "claimed" and case.assignee == actor and not case.pending_action:
        nav.insert(0, button("Cedi il caso", "release", case.ref, case.version))
    rows.append(nav)
    await session.commit()
    await render(callback, text, *rows)


async def deliver(callback: CallbackQuery, session: AsyncSession, case: Case,
                  kind: str, text: str, recipient: str = "") -> None:
    actor, group, version = callback.from_user.id, case.group_id, case.version
    outcome = kind == "outcome"
    items = await mod.reports(session, case)
    await session.commit()
    for report in items:
        if recipient and report.ref != recipient:
            continue
        if not await moderation_staff(callback.bot, actor):
            return
        await session.refresh(case)
        await session.refresh(report)
        target = report.reporter_id
        valid = (target is not None and case.version == version and case.status == ("closed" if outcome else "claimed")
                 and case.assignee == actor and (outcome or not report.only_outcome)
                 and group == group_registry.get_group_id()
                 and not await mod.conflicts(session, case, actor))
        reserved = valid and await mod.reserve_delivery(session, report, kind)
        await session.commit()
        if not reserved:
            continue
        try:
            markup = keyboard([report_button("Stato", "status", report.ref)], contact=True) if outcome else None
            await callback.bot.send_message(target, text, parse_mode=None, reply_markup=markup,
                                            protect_content=True, request_timeout=5)
        except (TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter):
            sent = False
        except Exception:
            continue  # ambiguous delivery: do not repeat automatically
        else:
            sent = True
        if outcome:
            report.outcome_sent = sent
            report.outcome_pending = False
        else:
            report.reply_sent = sent
            report.reply_pending = False
        await session.commit()


async def deliver_outcome(callback: CallbackQuery, session: AsyncSession, case: Case,
                          text: str = "") -> None:
    outcome = OUTCOME_TEXTS.get(case.outcome, "Verifica conclusa.")
    await deliver(callback, session, case, "outcome", f"{text}\n{outcome}" if text else outcome)


def outcomes(case: Case, token: str = "") -> list[list[InlineKeyboardButton]]:
    return [[button(label, "end", case.ref, case.version, key + ("." + token if token else ""))]
            for key, label in OUTCOMES.items() if key != "filter" or case.kind == "appeal"]


async def reply_flow(callback: CallbackQuery, session: AsyncSession, case: Case,
                     action: str, arg: str) -> bool:
    actor, ref, version = callback.from_user.id, case.ref, case.version
    back = [button("Indietro", "view", ref, version)]
    ai = action == "generate"
    if ai and not settings.moderation_ai_model.strip():
        return False
    if action == "reply":
        await session.commit()
        await render(callback, "Risposte pronte", *[
            [button(label, "preview", ref, version, key)] for key, label in REPLIES.items()
        ], back)
        return True

    intent, _, recipient = arg.partition(".")
    if intent not in REPLIES:
        return False
    destination = "Bozza da copiare"
    private = intent in ("ack", "clarify", "done")
    if private:
        items = await mod.reports(session, case)
        targets = {r.ref: f"Contributo {i}" for i, r in enumerate(items, 1) if not r.only_outcome}
        if intent == "clarify" and not recipient and len(targets) == 1:
            recipient = next(iter(targets))
        if intent != "done" and (not targets or (intent == "clarify" and recipient not in targets)):
            await session.commit()
            offset = int(recipient[1:]) if recipient.startswith("p") and recipient[1:].isdecimal() else 0
            if offset >= len(targets):
                offset = 0
            rows = [[button(name, "preview", ref, version, "clarify." + key)]
                    for key, name in list(targets.items())[offset:offset + 5]]
            if len(targets) > 5:
                rows.append(contribution_nav(case, offset, len(targets), recipients=True))
            title = "A chi chiedere dettagli?" if targets else "Tutti hanno scelto solo l’esito."
            await render(callback, title, *rows, back)
            return True
        destination = f"Segnalanti attivi · {len(items) if intent == 'done' else len(targets)}"
        if intent == "clarify":
            destination = targets[recipient]
            arg = f"clarify.{recipient}"
    await session.commit()
    text = moderation_drafts.TEXTS[intent]
    now = schedule_service.utcnow()
    if ai and ref not in _draft_running and actor not in _draft_times:
        _draft_running.add(ref)
        remember(_draft_times, actor, now + timedelta(seconds=30))
        try:
            text = await moderation_drafts.generate(intent)
        finally:
            _draft_running.discard(ref)
        if not await moderation_staff(callback.bot, actor):
            return True
        await session.refresh(case)
        valid = (case.version == version and case.assignee == actor
                 and not await mod.conflicts(session, case, actor))
        await session.commit()
        if not valid:
            return True
    rows = []
    if not ai and settings.moderation_ai_model.strip():
        rows.append([button("Riformula con IA", "generate", ref, version, arg)])
    if private:
        token = mod.reference()
        preview = Preview(token, intent, now + timedelta(minutes=5), text, recipient if intent == "clarify" else "")
        remember(_previews, (actor, ref, version), preview)
        back = [button("Indietro", "cancel_action", ref, version, token)]
        if intent == "done":
            text += "\n\nInvia e chiudi · scegli l’esito"
            rows.extend(outcomes(case, token))
        else:
            rows.insert(0, [button("Invia", "send", ref, version, token)])
    else:
        rows.append([InlineKeyboardButton(text="Copia testo", copy_text=CopyTextButton(text=text))])
    await render(callback, destination + " · Anteprima\n" + text, *rows, back)
    return True


async def show_detail(callback: CallbackQuery, session: AsyncSession, case: Case, row: Report) -> None:
    actor, version = callback.from_user.id, case.version
    await session.commit()
    if not await moderation_staff(callback.bot, actor):
        return
    await session.refresh(case)
    await session.refresh(row)
    source, msg_id = row.reporter_id, row.private_message_id
    allowed = (case.version == version and case.assignee == actor and case.status == "claimed"
               and case.group_id == group_registry.get_group_id() and not await mod.conflicts(session, case, actor))
    await session.commit()
    if not allowed or not source or not msg_id:
        return
    if row.copied_message_id and row.copied_to:
        await delete_copy(callback.bot, row.copied_to, row.copied_message_id)
    try:
        copy = await callback.bot.copy_message(actor, source, msg_id, protect_content=True, request_timeout=5)
    except Exception:
        await callback.message.answer("Dettagli non disponibili.")
        return
    await session.refresh(case)
    await session.refresh(row)
    if (case.version == version and case.assignee == actor
            and row.reporter_id == source and row.private_message_id == msg_id):
        row.copied_to, row.copied_message_id = actor, copy.message_id
        await session.commit()
    else:
        await session.commit()
        await delete_copy(callback.bot, actor, copy.message_id)


async def intervention(callback: CallbackQuery, session: AsyncSession, case: Case,
                       action: str, arg: str) -> bool:
    actor, ref, version = owner = (callback.from_user.id, case.ref, case.version)
    now = schedule_service.utcnow()
    available = actions.available(case)
    if action == "verified" and available:
        remember(_previews, owner, Preview("verified", "verified", now + timedelta(seconds=60)))
        await session.commit()
        await render(callback, "Originale verificato · scegli un intervento",
                     *[[button(actions.ACTIONS[key], "choose", ref, version, key)] for key in available],
                     [button("Annulla", "cancel_action", ref, version, "verified")])
        return True
    if action == "cancel_action":
        take(arg, owner)
    elif action == "missing" and available:
        await mod.transition(session, case, actor, original_unavailable=True)
    elif action == "execute":
        preview = take(arg, owner)
        if preview and preview.intent == "ban" and "ban" in available:
            remember(_previews, owner, Preview(mod.reference(), "approve_ban", now + timedelta(minutes=5)))
        elif preview and preview.intent in ("delete", "warn", "mute", "rectify"):
            result = await actions.execute(callback.bot, session, case, actor, preview.intent, version)
            await callback.message.answer(result, protect_content=True)
        else:
            await callback.message.answer("Conferma scaduta. Riapri la pratica.", protect_content=True)
    elif action == "reconcile" and arg in ("yes", "no"):
        result = await actions.reconcile(callback.bot, session, case, actor, arg == "yes")
        await callback.message.answer(result, protect_content=True)
    elif action in ("choose", "rectify"):
        if action == "rectify" and actions.can_rectify(case):
            arg, text = "rectify", "Rettifica solo il warn emesso da questa pratica."
        elif action == "choose" and arg in available and take("verified", owner):
            text = f"#{case.id} · {actions.ACTIONS[arg]} · utente {case.author_id} · messaggio {case.message_id}"
            if arg == "ban":
                text += f"\n{BAN_WARNING}\nServe l’approvazione di un secondo moderatore."
        else:
            return False
        token = mod.reference()
        remember(_previews, owner, Preview(token, arg, now + timedelta(seconds=60)))
        await session.commit()
        label = "Richiedi ban" if arg == "ban" else "Conferma " + actions.ACTIONS.get(arg, "rettifica")
        await render(callback, text + "\nConferma entro 60 secondi.", [button(label, "execute", ref, version, token)],
                     [button("Annulla", "cancel_action", ref, version, token)])
        return True
    return False


async def close_case(callback: CallbackQuery, session: AsyncSession, case: Case,
                     outcome: str, text: str = "") -> None:
    if outcome not in OUTCOMES or (outcome == "filter" and case.kind != "appeal"):
        return
    if not await mod.transition(session, case, callback.from_user.id, status="closed",
                                closed_at=schedule_service.utcnow(), outcome=outcome):
        return
    items = await mod.reports(session, case)
    copies = [(r.copied_to, r.copied_message_id) for r in items if r.copied_to and r.copied_message_id]
    for item in items:
        item.copied_to = item.copied_message_id = None
    await session.commit()
    await deliver_outcome(callback, session, case, text)
    for chat, msg in copies:
        await delete_copy(callback.bot, chat, msg)


async def handle_owned(callback: CallbackQuery, session: AsyncSession, case: Case,
                       action: str, arg: str) -> bool:
    """Return True when the click already displayed a new screen."""
    actor, ref, version = owner = (callback.from_user.id, case.ref, case.version)
    if action in ("verified", "choose", "cancel_action", "execute", "rectify", "missing", "reconcile"):
        return await intervention(callback, session, case, action, arg)
    if case.pending_action and action != "detail":
        return False
    if action == "release":
        await mod.transition(session, case, actor, status="open", assignee=None,
                             notify_at=schedule_service.utcnow() if case.urgent else None,
                             notified_id=None, notify_attempts=0)
    elif action in ("affected", "detail"):
        row = next((r for r in await mod.reports(session, case) if r.ref == arg), None)
        if row and action == "detail":
            await show_detail(callback, session, case, row)
            return True
        if row and row.about_me and case.kind == "episode" and await mod.transition(session, case, actor):
            row.affected_confirmed = True
    elif action in ("reply", "generate", "preview"):
        return await reply_flow(callback, session, case, action, arg)
    elif action == "close":
        await session.commit()
        await render(callback, "Chiudi e comunica l’esito ai segnalanti", *outcomes(case),
                     [button("Annulla", "view", ref, version)])
        return True
    elif action == "end":
        outcome, _, token = arg.partition(".")
        preview = take(token, owner)
        if not token or (preview and preview.intent == "done"):
            await close_case(callback, session, case, outcome, preview.text if preview else "")
    elif action == "send":
        preview = take(arg, owner)
        if preview and preview.intent in ("ack", "clarify") and await mod.transition(session, case, actor):
            await session.commit()
            await deliver(callback, session, case, preview.intent, preview.text, preview.recipient)
    return False


@router.callback_query(ModCaseCb.filter())
async def case_callback(callback: CallbackQuery, callback_data: ModCaseCb,
                        db_session: AsyncSession) -> None:
    prune_ui()
    actor = callback.from_user.id
    message = callback.message
    await db_session.commit()
    if (not isinstance(message, Message) or message.chat.type != "private"
            or message.chat.id != actor or not await moderation_staff(callback.bot, actor)):
        await callback.answer("Moderazione non disponibile. Usa il contatto staff.", show_alert=True)
        return
    await callback.answer()
    action, ref = callback_data.action, callback_data.ref
    version, arg = callback_data.version, callback_data.arg
    if action == "queue":
        await queue(callback, db_session, arg or "open", version)
        return
    if action == "joins":
        signal = await mod.ingress_signal(db_session, group_registry.get_group_id())
        await db_session.commit()
        if not signal:
            await render(callback, "Nessun segnale attuale.", [button("Indietro", "queue")])
            return
        await render(callback, "Due account con ingressi recenti osservati e episodi "
                     "confermati in 15 minuti. Il proprietario può valutare Info gruppo → "
                     "Modifica → Tipo di gruppo → Chi può inviare messaggi → Solo i membri → "
                     "Approva i nuovi membri. Controlla gli inviti alternativi e riesamina "
                     "entro 24 ore.", [button("Indietro", "queue")])
        return
    group = group_registry.get_group_id()
    case = await db_session.scalar(mod.visible_cases(group, actor).where(Case.ref == ref))
    if case is None:
        await db_session.commit()
        await render(callback, "Pratica non disponibile.", [button("Apri coda", "queue")])
        return
    if case.assignee is not None and case.assignee != actor and case.status == "claimed":
        assignee = case.assignee
        await db_session.commit()
        if await lost_moderation_role(callback.bot, group, assignee):
            await db_session.refresh(case)
            if case.assignee == assignee and case.status == "claimed":
                await mod.change(db_session, case, status="open", assignee=None,
                                 notify_at=schedule_service.utcnow(), notify_attempts=0, notified_id=None)
                await db_session.commit()
    if action in ("view", "more") or case.version != version:
        offset = int(arg) if action == "more" and arg.isdecimal() else 0
        await sheet(callback, db_session, case, offset)
        return
    if action == "claim":
        await mod.claim(db_session, case, actor)
    elif action == "approve_ban" and case.assignee and case.assignee != actor:
        request = ban_request(case)
        if request and request.token == arg and take(arg, (case.assignee, ref, version)):
            result = await actions.execute(callback.bot, db_session, case, case.assignee, "ban",
                                           version, approver=actor)
        else:
            result = "Richiesta di ban scaduta o annullata."
        await callback.message.answer(result, protect_content=True)
    elif action == "retry_outcome" and case.status == "closed" and case.assignee == actor:
        if await mod.change(db_session, case):
            await db_session.commit()
            await deliver_outcome(callback, db_session, case)
    elif action == "reopen" and case.status == "closed":
        await mod.reopen(db_session, case)
    elif case.status == "claimed" and case.assignee == actor:
        if await handle_owned(callback, db_session, case, action, arg):
            return
    await db_session.commit()
    await sheet(callback, db_session, case)


# A denied or malformed private case button must terminate without exposing data.
@router.callback_query(F.data.startswith(f"{ModCaseCb.__prefix__}:"))
async def expired(callback: CallbackQuery) -> None:
    await callback.answer("Pulsante scaduto.", show_alert=True)
