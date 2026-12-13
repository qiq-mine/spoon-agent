#!/usr/bin/env python3
"""Draw one avatar per assistant from the work that assistant does.

engineering: code brackets, for review and implementation.
knowledge: an open book, for documents and explanations.
operations: rising bars, for launch and growth.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SIZE = 256
SCALE = 4

ENGINEERING = (30, 58, 95)
KNOWLEDGE = (27, 84, 66)
OPERATIONS = (156, 66, 33)
INK = (247, 249, 252)
PAPER = (247, 241, 230)
MARK = (240, 193, 75)


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def mix(left: tuple[int, int, int], right: tuple[int, int, int], amount: float) -> tuple[int, int, int]:
    amount = clamp(amount, 0.0, 1.0)
    return tuple(int(left[index] + (right[index] - left[index]) * amount) for index in range(3))


def coverage_from_distance(distance: float) -> float:
    return clamp(0.5 - distance, 0.0, 1.0)


def circle_distance(x: float, y: float, cx: float, cy: float, radius: float) -> float:
    return ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5 - radius


def segment_distance(x: float, y: float, x1: float, y1: float, x2: float, y2: float, radius: float) -> float:
    vx, vy = x2 - x1, y2 - y1
    length_sq = vx * vx + vy * vy
    if length_sq == 0:
        return ((x - x1) ** 2 + (y - y1) ** 2) ** 0.5 - radius
    t = clamp(((x - x1) * vx + (y - y1) * vy) / length_sq, 0.0, 1.0)
    px, py = x1 + t * vx, y1 + t * vy
    return ((x - px) ** 2 + (y - py) ** 2) ** 0.5 - radius


def round_box_distance(x: float, y: float, left: float, top: float, width: float, height: float, radius: float) -> float:
    half_w, half_h = width / 2, height / 2
    qx = abs(x - (left + half_w)) - half_w + radius
    qy = abs(y - (top + half_h)) - half_h + radius
    outside = (max(qx, 0.0) ** 2 + max(qy, 0.0) ** 2) ** 0.5
    inside = min(max(qx, qy), 0.0)
    return outside + inside - radius


def stroke(x: float, y: float, points: list[tuple[float, float]], radius: float) -> float:
    best = 1.0
    for start, end in zip(points, points[1:]):
        best = min(best, segment_distance(x, y, start[0], start[1], end[0], end[1], radius))
    return best


def sample_engineering(x: float, y: float) -> tuple[int, int, int, int]:
    symbol = min(
        stroke(x, y, [(86, 104), (64, 128), (86, 152)], 7),
        stroke(x, y, [(112, 156), (144, 100)], 7),
        stroke(x, y, [(170, 104), (192, 128), (170, 152)], 7),
    )
    return compose(ENGINEERING, INK, symbol, x, y)


def sample_knowledge(x: float, y: float) -> tuple[int, int, int, int]:
    pages = min(
        round_box_distance(x, y, 72, 92, 50, 84, 8),
        round_box_distance(x, y, 134, 92, 50, 84, 8),
    )
    bookmark = round_box_distance(x, y, 158, 78, 14, 52, 3)
    color = PAPER
    distance = pages
    if bookmark < pages:
        color = MARK
        distance = bookmark
    return compose(KNOWLEDGE, color, distance, x, y)


def sample_operations(x: float, y: float) -> tuple[int, int, int, int]:
    bars = min(
        round_box_distance(x, y, 70, 132, 32, 48, 6),
        round_box_distance(x, y, 112, 104, 32, 76, 6),
        round_box_distance(x, y, 154, 76, 32, 104, 6),
    )
    baseline = segment_distance(x, y, 66, 186, 190, 186, 3)
    color = INK
    distance = bars
    if baseline < bars:
        color = MARK
        distance = baseline
    return compose(OPERATIONS, color, distance, x, y)


def compose(background: tuple[int, int, int], foreground: tuple[int, int, int], symbol_distance: float, x: float, y: float) -> tuple[int, int, int, int]:
    alpha = coverage_from_distance(circle_distance(x, y, 128, 128, 116))
    if alpha <= 0:
        return (0, 0, 0, 0)
    rgb = mix(background, foreground, coverage_from_distance(symbol_distance))
    return (*rgb, int(round(255 * alpha)))


def render(sample) -> bytes:
    rows = bytearray()
    samples = SCALE * SCALE
    for y in range(SIZE):
        rows.append(0)
        for x in range(SIZE):
            total = [0, 0, 0, 0]
            for sy in range(SCALE):
                for sx in range(SCALE):
                    fx = x + (sx + 0.5) / SCALE
                    fy = y + (sy + 0.5) / SCALE
                    pixel = sample(fx, fy)
                    for channel in range(4):
                        total[channel] += pixel[channel]
            rows.extend(channel // samples for channel in total)
    return png_bytes(SIZE, SIZE, bytes(rows))


def chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def png_bytes(width: int, height: int, raw: bytes) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def main() -> None:
    targets = {
        ROOT / "agents/engineering/avatar.png": sample_engineering,
        ROOT / "agents/knowledge/avatar.png": sample_knowledge,
        ROOT / "agents/operations/avatar.png": sample_operations,
    }
    for path, sample in targets.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(render(sample))
        print(path.relative_to(ROOT))


if __name__ == "__main__":
    main()
