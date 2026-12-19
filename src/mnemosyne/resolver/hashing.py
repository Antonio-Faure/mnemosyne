"""Perceptual hash for resolver images (near-duplicate detection)."""

from __future__ import annotations

import io

from PIL import Image, ImageOps


def dhash(data: bytes | None, size: int = 8) -> str | None:
    """Return a 64-bit difference hash as hex (16 chars), or None.

    The same photograph re-encoded/cropped by another aggregator usually has a
    small Hamming distance; exact URL matching cannot catch that.
    """
    if not data:
        return None
    try:
        image = Image.open(io.BytesIO(data)).convert("L")
    except Exception:  # noqa: BLE001 - a bad preview must not break recording
        return None
    image = ImageOps.exif_transpose(image).resize((size + 1, size), Image.LANCZOS)
    pixels = list(image.getdata())
    bits = 0
    for row in range(size):
        offset = row * (size + 1)
        for col in range(size):
            bits = (bits << 1) | (
                1 if pixels[offset + col] > pixels[offset + col + 1] else 0
            )
    return f"{bits:0{size * size // 4}x}"


def hamming(left: str | None, right: str | None) -> int:
    if not left or not right:
        return 10**9
    try:
        return (int(left, 16) ^ int(right, 16)).bit_count()
    except ValueError:
        return 10**9
