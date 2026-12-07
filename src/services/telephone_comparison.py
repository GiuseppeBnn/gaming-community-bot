"""Local, bounded first/last collage using photos already stored on Telegram."""

from __future__ import annotations

import asyncio
from contextlib import aclosing
from io import BytesIO

from aiogram import Bot
from PIL import Image, ImageDraw, ImageFont, ImageOps

MAX_BYTES = 4 * 1024 * 1024  # per source
MAX_PIXELS = 4_000_000  # checked before decoding
_TILE = (656, 720)
_GAP = 16
_HEADER = 80
_BG = "#111827"


async def _photo(bot: Bot, file_id: str) -> bytes:
    file = await bot.get_file(file_id, request_timeout=6)
    if not file.file_path or (file.file_size is not None and file.file_size > MAX_BYTES):
        raise ValueError("Comparison source missing or too large")
    data = bytearray()
    stream = bot.session.stream_content(
        url=bot.session.api.file_url(bot.token, file.file_path),
        timeout=8,
        raise_for_status=True,
    )
    async with aclosing(stream):
        async for chunk in stream:
            if len(data) + len(chunk) > MAX_BYTES:
                raise ValueError("Comparison source too large")
            data.extend(chunk)
    return bytes(data)


def _tile(data: bytes) -> Image.Image:
    with Image.open(BytesIO(data), formats=("JPEG", "PNG")) as source:
        if source.width * source.height > MAX_PIXELS or getattr(source, "is_animated", False):
            raise ValueError("Unsupported comparison dimensions or animation")
        # Preserve the full frame and its orientation; only shrink and letterbox.
        with ImageOps.exif_transpose(source) as oriented:
            oriented.thumbnail(_TILE, Image.Resampling.LANCZOS)
            return oriented.convert("RGB")


def _compose(first: bytes, last: bytes) -> bytes:
    with _tile(first) as left, _tile(last) as right, Image.new(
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
        first = await _photo(bot, first_file_id)
        last = await _photo(bot, last_file_id)
    return await asyncio.to_thread(_compose, first, last)
