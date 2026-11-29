"""Vygeneruje PNG ikony (bez závislostí). Spuštění: python3 scripts/make_icons.py"""
import math
import struct
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "app" / "static" / "icons"
TOP, BOTTOM = (0xC8, 0xE6, 0xD3), (0xA6, 0xD3, 0xB8)
GLYPH = (0x2A, 0x2A, 0x28)


def png(path, w, h, pixels):
    raw = b"".join(b"\x00" + bytes(pixels[y * w * 4:(y + 1) * w * 4]) for y in range(h))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
    data += chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")
    path.write_bytes(data)


def seg_dist(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - ax - t * dx, py - ay - t * dy)


def rrect_sd(px, py, size, r):
    # signed distance to rounded square [0,size]
    c = size / 2
    qx, qy = abs(px - c) - (c - r), abs(py - c) - (c - r)
    return math.hypot(max(qx, 0), max(qy, 0)) + min(max(qx, qy), 0) - r


def render(size, radius_frac, scale=1.0, background=True):
    s = size / 512
    k = scale
    def tr(x, y):  # škálování glyphu kolem středu
        return ((256 + (x - 256) * k) * s, (256 + (y - 256) * k) * s)
    chev1 = [tr(156, 272), tr(256, 172), tr(356, 272)]
    chev2 = [tr(156, 372), tr(256, 272), tr(356, 372)]
    half = 26 * s * k
    rad = radius_frac * size
    px = []
    for y in range(size):
        t = y / (size - 1)
        bg = tuple(round(TOP[i] + (BOTTOM[i] - TOP[i]) * t) for i in range(3))
        for x in range(size):
            cx, cy = x + 0.5, y + 0.5
            a_bg = 1.0
            if background and rad > 0:
                a_bg = max(0.0, min(1.0, 0.5 - rrect_sd(cx, cy, size, rad)))
            d1 = min(seg_dist(cx, cy, *chev1[0], *chev1[1]), seg_dist(cx, cy, *chev1[1], *chev1[2]))
            d2 = min(seg_dist(cx, cy, *chev2[0], *chev2[1]), seg_dist(cx, cy, *chev2[1], *chev2[2]))
            c1 = max(0.0, min(1.0, half - d1 + 0.5))
            c2 = max(0.0, min(1.0, half - d2 + 0.5)) * 0.35
            white = max(c1, c2) if c1 else c2
            if background:
                r, g, b = (round(bg[i] + (GLYPH[i] - bg[i]) * white) for i in range(3))
                px += [r, g, b, round(255 * a_bg)]
            else:
                px += [255, 255, 255, round(255 * max(c1, c2 / 0.35 if c2 else 0))]
    return px


OUT.mkdir(parents=True, exist_ok=True)
for name, size, rad, scale, bg in [
    ("icon-192.png", 192, 0.22, 1.0, True),
    ("icon-512.png", 512, 0.22, 1.0, True),
    ("icon-maskable-512.png", 512, 0.0, 0.78, True),
    ("apple-touch-icon.png", 180, 0.0, 0.9, True),
    ("badge-72.png", 72, 0.0, 1.25, False),
]:
    png(OUT / name, size, size, render(size, rad, scale, bg))
    print("✓", name)
