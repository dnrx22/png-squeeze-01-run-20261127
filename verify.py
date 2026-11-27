#!/usr/bin/env python3
"""Verify outputs: pixel-exact vs inputs + output format constraints."""
import os
import struct
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from main import decode_png  # noqa: E402

ALLOWED = {b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"}


def check_format(path):
    data = open(path, "rb").read()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "bad signature"
    pos = 8
    chunks = []
    idat_count = 0
    while pos < len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        cdata = data[pos + 8:pos + 8 + length]
        crc_stored = struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])[0]
        crc_real = zlib.crc32(ctype + cdata) & 0xFFFFFFFF
        assert crc_stored == crc_real, "bad CRC in %s" % ctype
        assert ctype in ALLOWED, "disallowed chunk %s" % ctype
        chunks.append(ctype)
        if ctype == b"IDAT":
            idat_count += 1
        if ctype == b"IHDR":
            w, h, bd, ct, _, _, inter = struct.unpack(">IIBBBBB", cdata)
            assert bd == 8, "bit depth %d" % bd
            assert inter == 0, "interlaced"
            assert ct in (0, 2, 3, 4, 6), "colour type %d" % ct
        pos += 12 + length
    assert chunks[0] == b"IHDR" and chunks[-1] == b"IEND", "chunk order"
    assert idat_count == 1, "IDAT count %d" % idat_count
    return w, h


def main():
    in_dir, out_dir = sys.argv[1], sys.argv[2]
    ok = True
    for root, _d, files in os.walk(in_dir):
        for name in sorted(files):
            if not name.lower().endswith(".png"):
                continue
            ip = os.path.join(root, name)
            op = os.path.join(out_dir, os.path.relpath(ip, in_dir))
            w1, h1, rgba1 = decode_png(open(ip, "rb").read())
            w2, h2 = check_format(op)
            w3, h3, rgba3 = decode_png(open(op, "rb").read())
            exact = (w1, h1) == (w3, h3) and rgba1 == rgba3
            print("%s: %dx%d fmt-ok=%s pixel-exact=%s" %
                  (os.path.relpath(ip, in_dir), w2, h2, True, exact))
            ok = ok and exact
    print("ALL PIXEL-EXACT" if ok else "MISMATCH FOUND")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
