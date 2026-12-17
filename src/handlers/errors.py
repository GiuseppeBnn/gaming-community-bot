"""
Global fallback for exceptions that escape a handler.

Without this, an unhandled exception dies in the log and the user just sees a
silent bot: no reply, and for a callback the button keeps its loading spinner
until Telegram times it out. Registered on the **Dispatcher** (``dp.errors``)
rather than a router, so it covers every one of the registered handlers.

Two deliberate non-goals:

* **No session rollback here.** ``DbSessionMiddleware`` opens the session with
  ``async with async_session_maker()``, and leaving that block closes the session,
  which discards any uncommitted transaction. A handler that raised before its
  ``commit()`` has already left nothing behind — an explicit rollback here would
  be dead code operating on a session this function cannot reach anyway.
* **No re-raise.** Returning True marks the update handled so aiogram's polling
  loop keeps going.

The bot is Italian-facing, so the user-visible string is Italian; everything
aimed at the maintainer (log lines) stays English like the rest of the code.
"""

from __future__ import annotations

import logging

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import ErrorEvent
from aiogram.types.update import UpdateTypeLookupError

log = logging.getLogger(__name__)

# No `router` here on purpose: `on_error` is registered on the **dispatcher**
# (`dp.errors.register`, see main.py) so it covers every router. A module-level
# Router would be dead code, and `tests/unit/test_router_order.py` discovers
# registrable modules by looking for exactly that attribute.

_USER_MESSAGE = (
    "⚠️ Qualcosa è andato storto. L'errore è stato registrato — riprova tra poco."
)

# Telegram rejects these for reasons that are normal in a callback-heavy bot and
# say nothing about our code: re-rendering a keyboard into identical content, or
# a user tapping a button on a message old enough that the query expired. They
# are noise at WARNING and must never produce a scary message to the user.
_BENIGN_FRAGMENTS = (
    "message is not modified",
    "query is too old",
    "message to edit not found",
    "message can't be deleted",
)


def _is_benign(exc: Exception) -> bool:
    if not isinstance(exc, TelegramBadRequest):
        return False
    text = str(exc).lower()
    return any(fragment in text for fragment in _BENIGN_FRAGMENTS)


async def on_error(event: ErrorEvent) -> bool:
    """Log an escaped exception with enough context to act on, then tell the user.

    Returns True (update handled) so polling continues.
    """
    update = event.update
    message = update.message or (
        update.callback_query.message if update.callback_query else None
    )
    try:
        update_type = update.event_type
    except UpdateTypeLookupError:
        update_type = "unknown"
    # Keep the error class in the template for alert deduplication, without
    # retaining the exception or its potentially sensitive traceback.
    error_type = type(event.exception).__name__
    details = f"error_type={error_type} | update_type=%s update_id=%s"

    if _is_benign(event.exception):
        log.debug(f"Benign Telegram rejection | {details}", update_type, update.update_id)
        # Still stop the button's spinner, or the UI looks stuck.
        if update.callback_query is not None:
            try:
                await update.callback_query.answer()
            except Exception:  # noqa: BLE001 — best effort; the query may be expired
                pass
        return True

    log.error(f"Unhandled exception in handler | {details}", update_type, update.update_id)

    # Telling the user is best-effort: the failure may itself be the send path
    # (bot blocked, chat gone), and a raise here would replace a logged bug with
    # an unlogged one.
    try:
        if update.callback_query is not None:
            await update.callback_query.answer(_USER_MESSAGE, show_alert=True)
        elif message is not None:
            await message.answer(_USER_MESSAGE)
    except Exception:  # noqa: BLE001 — nothing useful left to do
        log.warning("Could not deliver the error notice to the user.")

    return True
