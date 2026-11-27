#!/usr/bin/env python3
"""Lossless PNG re-encoder for make.fun png-squeeze-01-run-20261127.

Reads every *.png under MAKEFUN_INPUT_DIR (default /input), decodes each
one, and re-encodes it losslessly as small as possible, writing the result
to MAKEFUN_OUTPUT_DIR (default /output) with the same relative filename.

Stdlib only. Deterministic: fixed filter heuristic, fixed zlib settings,
no clock, no randomness, no network.
"""

import os
import struct
import sys
import zlib

PNG_SIG = b"\x89PNG\r\n\x1a\n"


def chunk(ctype, data):
    out = struct.pack(">I", len(data)) + ctype + data
    out += struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)
    return out


def paeth_predictor(a, b, c):
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def decode_png(data):
    """Decode a PNG (bit depth 8, non-interlaced) to (w, h, rgba bytes)."""
    if data[:8] != PNG_SIG:
        raise ValueError("not a PNG file")
    pos = 8
    width = height = None
    bit_depth = None
    color_type = None
    interlace = None
    palette = None
    trns = None
    idat = bytearray()
    while pos < len(data):
        if pos + 8 > len(data):
            raise ValueError("truncated chunk header")
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        cdata = data[pos + 8:pos + 8 + length]
        if len(cdata) != length:
            raise ValueError("truncated chunk body")
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _, _, interlace = struct.unpack(
                ">IIBBBBB", cdata)
        elif ctype == b"PLTE":
            palette = cdata
        elif ctype == b"tRNS":
            trns = cdata
        elif ctype == b"IDAT":
            idat += cdata
        elif ctype == b"IEND":
            break
        pos += 8 + length + 4
    if width is None:
        raise ValueError("missing IHDR")
    if bit_depth != 8:
        raise ValueError("unsupported bit depth %d" % bit_depth)
    if interlace != 0:
        raise ValueError("interlaced PNG not supported")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color_type]
    raw = zlib.decompress(bytes(idat))
    stride = width * channels
    if len(raw) != height * (stride + 1):
        raise ValueError("unexpected decompressed size")
    # Unfilter rows.
    rows = []
    prev = bytearray(stride)
    off = 0
    for _ in range(height):
        ftype = raw[off]
        off += 1
        row = bytearray(raw[off:off + stride])
        off += stride
        if ftype == 0:
            pass
        elif ftype == 1:
            for i in range(channels, stride):
                row[i] = (row[i] + row[i - channels]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = row[i - channels] if i >= channels else 0
                row[i] = (row[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                a = row[i - channels] if i >= channels else 0
                b = prev[i]
                c = prev[i - channels] if i >= channels else 0
                row[i] = (row[i] + paeth_predictor(a, b, c)) & 0xFF
        else:
            raise ValueError("unknown filter type %d" % ftype)
        rows.append(bytes(row))
        prev = row
    # Convert to RGBA.
    rgba = bytearray(width * height * 4)
    for y, row in enumerate(rows):
        dst = y * width * 4
        if color_type == 6:
            rgba[dst:dst + stride] = row
        elif color_type == 2:
            for x in range(width):
                s = x * 3
                d = dst + x * 4
                rgba[d] = row[s]
                rgba[d + 1] = row[s + 1]
                rgba[d + 2] = row[s + 2]
                rgba[d + 3] = 255
        elif color_type == 0:
            for x in range(width):
                g = row[x]
                d = dst + x * 4
                rgba[d] = g
                rgba[d + 1] = g
                rgba[d + 2] = g
                rgba[d + 3] = 255
        elif color_type == 4:
            for x in range(width):
                g = row[x * 2]
                d = dst + x * 4
                rgba[d] = g
                rgba[d + 1] = g
                rgba[d + 2] = g
                rgba[d + 3] = row[x * 2 + 1]
        elif color_type == 3:
            for x in range(width):
                idx = row[x]
                d = dst + x * 4
                rgba[d] = palette[idx * 3]
                rgba[d + 1] = palette[idx * 3 + 1]
                rgba[d + 2] = palette[idx * 3 + 2]
                if trns is not None and idx < len(trns):
                    rgba[d + 3] = trns[idx]
                else:
                    rgba[d + 3] = 255
    return width, height, bytes(rgba)


def _filter_row(row, prev, bpp, ftype):
    n = len(row)
    if ftype == 0:
        return bytes(row)
    if ftype == 1:
        left = b"\x00" * bpp + row[:-bpp]
        return bytes((a - b) & 0xFF for a, b in zip(row, left))
    if ftype == 2:
        return bytes((a - b) & 0xFF for a, b in zip(row, prev))
    if ftype == 3:
        left = b"\x00" * bpp + row[:-bpp]
        return bytes((a - ((b + c) >> 1)) & 0xFF
                     for a, b, c in zip(row, left, prev))
    # Paeth
    out = bytearray(n)
    for i in range(n):
        a = row[i - bpp] if i >= bpp else 0
        b = prev[i]
        c = prev[i - bpp] if i >= bpp else 0
        out[i] = (row[i] - paeth_predictor(a, b, c)) & 0xFF
    return bytes(out)


def _score_filtered(filt, limit):
    s = 0
    for b in filt[:limit]:
        s += b if b < 128 else 256 - b
    return s


def _filter_rows(rows, bpp):
    """Apply a per-row filter heuristic; return filtered scanlines bytes.

    Filters are scored on a short prefix of each row only, then the winning
    filter is applied once to the full row. This keeps the search cheap:
    scoring five filters on the whole row would cost five full passes.
    """
    out = bytearray()
    prev = bytes(len(rows[0]))
    sample = 512
    for row in rows:
        head = row[:sample]
        prev_head = prev[:sample]
        best = None
        best_ftype = 0
        for ftype in (0, 1, 2, 3, 4):
            filt = _filter_row(head, prev_head, bpp, ftype)
            sc = _score_filtered(filt, sample)
            if best is None or sc < best:
                best = sc
                best_ftype = ftype
        out.append(best_ftype)
        out += _filter_row(row, prev, bpp, best_ftype)
        prev = row
    return bytes(out)


def _candidate_grey(rgba, width, height):
    rows = []
    for y in range(height):
        base = y * width * 4
        rows.append(bytes(rgba[base + x * 4] for x in range(width)))
    return 1, rows, []


def _candidate_grey_alpha(rgba, width, height):
    rows = []
    for y in range(height):
        base = y * width * 4
        row = bytearray(width * 2)
        for x in range(width):
            s = base + x * 4
            row[x * 2] = rgba[s]
            row[x * 2 + 1] = rgba[s + 3]
        rows.append(bytes(row))
    return 2, rows, []


def encode_png(width, height, rgba):
    """Try the applicable candidates; return the smallest valid PNG bytes."""
    n = width * height
    opaque = rgba[3::4] == b"\xff" * n
    grey = rgba[0::4] == rgba[1::4] and rgba[0::4] == rgba[2::4]
    cands = []  # (colour type, bpp, rows, extra chunks)
    pal = _candidate_palette(rgba, width, height)
    if pal is not None:
        cands.append((3,) + pal)
    if grey:
        if opaque:
            cands.append((0,) + _candidate_grey(rgba, width, height))
        cands.append((4,) + _candidate_grey_alpha(rgba, width, height))
    if opaque:
        cands.append((2,) + _candidate_rgb(rgba, width, height))
    cands.append((6,) + _candidate_rgba(rgba, width, height))
    best = None
    for color_type, bpp, rows, extra in cands:
        filtered = _filter_rows(rows, bpp)
        comp = zlib.compress(filtered, 9)
        ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
        png = PNG_SIG + chunk(b"IHDR", ihdr)
        for ctype, cdata in extra:
            png += chunk(ctype, cdata)
        png += chunk(b"IDAT", comp)
        png += chunk(b"IEND", b"")
        if best is None or len(png) < len(best):
            best = png
    return best


def _candidate_rgba(rgba, width, height):
    rows = []
    stride = width * 4
    for y in range(height):
        rows.append(rgba[y * stride:(y + 1) * stride])
    return 4, rows, []


def _candidate_rgb(rgba, width, height):
    rows = []
    for y in range(height):
        base = y * width * 4
        row = bytearray(width * 3)
        for x in range(width):
            s = base + x * 4
            d = x * 3
            row[d] = rgba[s]
            row[d + 1] = rgba[s + 1]
            row[d + 2] = rgba[s + 2]
        rows.append(bytes(row))
    return 3, rows, []


def _candidate_palette(rgba, width, height):
    """Palette candidate; returns None if more than 256 distinct colours."""
    index = {}
    order = []
    pix = bytearray(width * height)
    n = width * height
    for i in range(n):
        px = rgba[i * 4:i * 4 + 4]
        j = index.get(px)
        if j is None:
            if len(order) >= 256:
                return None
            j = len(order)
            index[px] = j
            order.append(px)
        pix[i] = j
    plte = b"".join(px[:3] for px in order)
    extra = [(b"PLTE", plte)]
    alphas = bytes(px[3] for px in order)
    if any(a != 255 for a in alphas):
        # tRNS may omit trailing 255 entries.
        last = len(alphas) - 1
        while last > 0 and alphas[last] == 255:
            last -= 1
        extra.append((b"tRNS", alphas[:last + 1]))
    rows = []
    for y in range(height):
        rows.append(bytes(pix[y * width:(y + 1) * width]))
    return 1, rows, extra


def main():
    in_dir = os.environ.get("MAKEFUN_INPUT_DIR") or "/input"
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR") or "/output"
    found = []
    for root, _dirs, files in os.walk(in_dir):
        for name in sorted(files):
            if name.lower().endswith(".png"):
                found.append(os.path.join(root, name))
    found.sort()
    if not found:
        print("no PNG files found under %s" % in_dir, file=sys.stderr)
        return 1
    for path in found:
        with open(path, "rb") as f:
            data = f.read()
        width, height, rgba = decode_png(data)
        out = encode_png(width, height, rgba)
        rel = os.path.relpath(path, in_dir)
        dest = os.path.join(out_dir, rel)
        os.makedirs(os.path.dirname(dest) or out_dir, exist_ok=True)
        with open(dest, "wb") as f:
            f.write(out)
        print("%s: %d -> %d bytes" % (rel, len(data), len(out)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
