"""Draw the assistant icons (heart, star, leaf, sun) as 128 px PNGs, with the standard library only.

    python3 deploy/chatwoot/agent_icons/make_icons.py

Each is a white shape on a round coloured disc, the shape of Chatwoot's avatars.
The seed attaches the one a client's ``[agent] icon`` names to Chatwoot's agent
bot. Keep the names in step with ``inbox_core.config.AGENT_ICONS``.
"""

from __future__ import annotations

import math
import struct
import zlib
from collections.abc import Callable
from pathlib import Path

SIZE = 128
SUPERSAMPLE = 3


def heart(x: float, y: float) -> bool:
    """Whether a point of the disc, in -1..1 units, is inside the heart."""
    x, y = x * 1.25, -y * 1.25 + 0.1
    return (x * x + y * y - 1) ** 3 - x * x * y**3 <= 0


STAR = [
    (
        (0.8 if i % 2 == 0 else 0.34) * math.sin(i * math.pi / 5),
        -(0.8 if i % 2 == 0 else 0.34) * math.cos(i * math.pi / 5),
    )
    for i in range(10)
]


def star(x: float, y: float) -> bool:
    """Whether the point is inside the five-pointed star."""
    inside = False
    for (x1, y1), (x2, y2) in zip(STAR, STAR[1:] + STAR[:1], strict=True):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def leaf(x: float, y: float) -> bool:
    """Whether the point is inside the leaf: two discs overlapping on a diagonal."""
    u, v = (x + y) / math.sqrt(2), (x - y) / math.sqrt(2)
    r, offset = 1.0, 0.62
    return math.hypot(u, v - offset) <= r and math.hypot(u, v + offset) <= r and abs(u) < 0.7


def sun(x: float, y: float) -> bool:
    """Whether the point is in the sun: a disc with eight rays."""
    radius = math.hypot(x, y)
    if radius <= 0.34:
        return True
    ray = abs(((math.atan2(y, x) + math.pi / 8) % (math.pi / 4)) - math.pi / 8)
    return 0.5 <= radius <= 0.8 and ray < 0.17


ICONS: dict[str, tuple[Callable[[float, float], bool], tuple[int, int, int]]] = {
    "heart": (heart, (0xC2, 0x3B, 0x57)),
    "star": (star, (0xD9, 0x8E, 0x04)),
    "leaf": (leaf, (0x3C, 0x8D, 0x5A)),
    "sun": (sun, (0xE0, 0x7A, 0x1F)),
}


def pixel(
    shape: Callable[[float, float], bool], colour: tuple[int, int, int], px: int, py: int
) -> tuple[int, ...]:
    """The RGBA of one pixel: the shape in white over the disc, edges smoothed by supersampling."""
    inside = ink = 0
    for sy in range(SUPERSAMPLE):
        for sx in range(SUPERSAMPLE):
            x = ((px + (sx + 0.5) / SUPERSAMPLE) / SIZE) * 2 - 1
            y = ((py + (sy + 0.5) / SUPERSAMPLE) / SIZE) * 2 - 1
            if math.hypot(x, y) <= 0.98:
                inside += 1
                ink += shape(x * 1.15, y * 1.15)
    total = SUPERSAMPLE * SUPERSAMPLE
    if not inside:
        return (0, 0, 0, 0)
    mix = ink / inside
    rgb = tuple(round(c + (255 - c) * mix) for c in colour)
    return (*rgb, round(255 * inside / total))


def png(rows: list[bytes]) -> bytes:
    """The PNG file bytes for RGBA ``rows``, one bytes object per pixel row."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        """One PNG chunk with its length and checksum."""
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    raw = b"".join(b"\x00" + row for row in rows)
    header = struct.pack(">IIBBBBB", SIZE, SIZE, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def main() -> None:
    """Write one PNG per icon beside this file."""
    here = Path(__file__).parent
    for name, (shape, colour) in ICONS.items():
        rows = [
            b"".join(bytes(pixel(shape, colour, px, py)) for px in range(SIZE))
            for py in range(SIZE)
        ]
        (here / f"{name}.png").write_bytes(png(rows))


if __name__ == "__main__":
    main()
