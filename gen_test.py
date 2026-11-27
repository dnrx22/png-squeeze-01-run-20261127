#!/usr/bin/env python3
"""Generate test screenshots as stored PNGs (type 6, filter 0, zlib level 0)."""
import os
import random
import struct
import zlib

W, H = 1280, 720


def write_stored_png(path, rgba):
    assert len(rgba) == W * H * 4
    raw = bytearray()
    stride = W * 4
    for y in range(H):
        raw.append(0)
        raw += rgba[y * stride:(y + 1) * stride]
    comp = zlib.compress(bytes(raw), 0)

    def chunk(ctype, data):
        return (struct.pack(">I", len(data)) + ctype + data +
                struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", W, H, 8, 6, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", comp) + chunk(b"IEND", b"")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(png)


def flat():
    # Big blocks of a few flat colours + thin stripes, <= 256 colours.
    cols = [(255, 0, 0, 255), (0, 200, 0, 255), (30, 80, 200, 255),
            (255, 255, 255, 255), (20, 20, 20, 255), (255, 200, 0, 255),
            (120, 0, 180, 255), (0, 180, 180, 255)]
    rgba = bytearray(W * H * 4)
    for y in range(H):
        for x in range(W):
            c = cols[(x // 160 + y // 120) % len(cols)]
            i = (y * W + x) * 4
            rgba[i:i + 4] = bytes(c)
    return bytes(rgba)


def gradient():
    rgba = bytearray(W * H * 4)
    for y in range(H):
        for x in range(W):
            i = (y * W + x) * 4
            rgba[i] = (x * 255) // (W - 1)
            rgba[i + 1] = (y * 255) // (H - 1)
            rgba[i + 2] = ((x + y) * 255) // (W + H - 2)
            rgba[i + 3] = 255
    return bytes(rgba)


def transparent():
    # Transparent background whose RGB is NOT zero (must be preserved),
    # with an opaque disc and a semi-transparent band.
    rgba = bytearray(W * H * 4)
    cx, cy, r = W // 2, H // 2, 260
    for y in range(H):
        for x in range(W):
            i = (y * W + x) * 4
            rgba[i] = 200
            rgba[i + 1] = 30
            rgba[i + 2] = 90
            rgba[i + 3] = 0
            dx, dy = x - cx, y - cy
            if dx * dx + dy * dy < r * r:
                rgba[i] = 40
                rgba[i + 1] = 220
                rgba[i + 2] = 130
                rgba[i + 3] = 255
            elif 100 < y < 160:
                rgba[i] = 255
                rgba[i + 1] = 255
                rgba[i + 2] = 255
                rgba[i + 3] = 128
    return bytes(rgba)


def grey():
    rgba = bytearray(W * H * 4)
    for y in range(H):
        for x in range(W):
            g = (x * 255) // (W - 1)
            i = (y * W + x) * 4
            rgba[i] = g
            rgba[i + 1] = g
            rgba[i + 2] = g
            rgba[i + 3] = 255
    return bytes(rgba)


def noisy():
    rnd = random.Random(1234)
    rgba = bytearray(W * H * 4)
    for i in range(0, len(rgba), 4):
        rgba[i] = rnd.randrange(256)
        rgba[i + 1] = rnd.randrange(256)
        rgba[i + 2] = rnd.randrange(256)
        rgba[i + 3] = 255
    return bytes(rgba)


def mixed():
    # Screenshot-like: flat UI panels plus a noisy photo patch.
    rgba = bytearray(flat())
    rnd = random.Random(99)
    for y in range(200, 500):
        for x in range(800, 1200):
            i = (y * W + x) * 4
            rgba[i] = rnd.randrange(256)
            rgba[i + 1] = rnd.randrange(256)
            rgba[i + 2] = rnd.randrange(256)
            rgba[i + 3] = 255
    return bytes(rgba)


if __name__ == "__main__":
    base = os.path.expanduser("~/workspace/makefun/builds/png-squeeze-01-run-20261127/test-input")
    write_stored_png(os.path.join(base, "flat.png"), flat())
    write_stored_png(os.path.join(base, "gradient.png"), gradient())
    write_stored_png(os.path.join(base, "transparent.png"), transparent())
    write_stored_png(os.path.join(base, "grey.png"), grey())
    write_stored_png(os.path.join(base, "noisy.png"), noisy())
    write_stored_png(os.path.join(base, "sub", "mixed.png"), mixed())
    print("test inputs written")
