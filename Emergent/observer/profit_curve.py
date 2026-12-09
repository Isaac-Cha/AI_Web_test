"""Render the small, cached profit chart used by the account list."""

import base64
import struct
import zlib


WIDTH, HEIGHT = 224, 72
POSITIVE = bytes((181, 62, 63, 255))
NEGATIVE = bytes((8, 114, 93, 255))
NEUTRAL = bytes((84, 105, 116, 255))
GRID = bytes((211, 224, 229, 255))


def png_chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def profit_curve_thumbnail(curve):
    if not curve:
        return None
    values = [profit for _, profit in curve]
    low, high = min(0, min(values)), max(0, max(values))
    if low == high:
        low, high = -1.0, 1.0
    pixels = bytearray(WIDTH * HEIGHT * 4)
    pad = 5

    def y(value):
        return pad + (HEIGHT - 1 - 2 * pad) * (high - value) / (high - low)

    def put(x, row, color):
        offset = (row * WIDTH + x) * 4
        pixels[offset:offset + 4] = color

    zero = y(0)
    for x in range(pad, WIDTH - pad):
        put(x, round(zero), GRID)
    points = [(pad + (WIDTH - 1 - 2 * pad) * index / max(1, len(values) - 1), y(value))
              for index, value in enumerate(values)]
    for (left, top), (right, bottom) in zip(points, points[1:]):
        steps = max(1, round(max(right - left, abs(bottom - top))))
        for step in range(steps + 1):
            x = round(left + (right - left) * step / steps)
            level = top + (bottom - top) * step / steps
            color = POSITIVE if level < zero else NEGATIVE if level > zero else NEUTRAL
            put(x, round(level), color)
            put(x, round(level) + 1, color)
    stride = WIDTH * 4
    scanlines = b"".join(b"\0" + pixels[offset:offset + stride] for offset in range(0, len(pixels), stride))
    header = struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 6, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", header) + png_chunk(b"IDAT", zlib.compress(scanlines))
    return base64.b64encode(png + png_chunk(b"IEND", b"")).decode("ascii")
