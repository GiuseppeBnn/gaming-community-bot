"""Local, bounded first/last collage using photos already stored on Telegram."""

from __future__ import annotations

import asyncio
from io import BytesIO

from aiogram import Bot
from PIL import Image, ImageDraw, ImageFont
from services import telegram_photo
_TILE = (656, 720)
_GAP = 16
_HEADER = 80
_BG = "#111827"


def _compose(first: bytes, last: bytes) -> bytes:
    with telegram_photo.thumbnail(first, _TILE) as left, telegram_photo.thumbnail(last, _TILE) as right, Image.new(
        "RGB",
        (_TILE[0] * 2 + _GAP * 3, _HEADER + max(left.height, right.height) + _GAP),
        _BG,
    ) as canvas:
        draw = ImageDraw.Draw(canvas)
        font = ImageFont.load_default(size=56)
        for index, (tile, label) in enumerate(((left, "PRIMA"), (right, "DOPO"))):
            center = _GAP + _TILE[0] // 2 + index * (_TILE[0] + _GAP)
            draw.text((center, _HEADER // 2), label, anchor="mm", font=font, fill="white")
            canvas.paste(tile, (center - tile.width // 2, _HEADER))
        with BytesIO() as output:
            canvas.save(output, format="JPEG", quality=90)
            return output.getvalue()


async def build(bot: Bot, first_file_id: str, last_file_id: str) -> bytes:
    # Total network bound even when both getFile and download approach their own timeouts.
    async with asyncio.timeout(16):
        first = await telegram_photo.download(bot, first_file_id)
        last = await telegram_photo.download(bot, last_file_id)
    return await asyncio.to_thread(_compose, first, last)
