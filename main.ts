// png-squeeze: lossless PNG re-encoder.
// Reads every *.png under the input dir, re-encodes each one as small as
// possible without losing a single pixel, and writes the result to the
// output dir with the same relative filename.
//
// Only Node built-ins are used (node:zlib, node:fs, node:path). No network,
// no randomness, no timestamps in the output: same input -> same bytes.

import { inflateSync, deflateSync, constants as zlibConstants } from "node:zlib";
import * as fs from "node:fs";
import * as path from "node:path";

// ---------------------------------------------------------------- CRC32
// Standard PNG CRC (polynomial 0xEDB88320, reflected).
const CRC_TABLE: Uint32Array = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) {
      c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    }
    table[n] = c >>> 0;
  }
  return table;
})();

function crc32(buf: Buffer, start = 0, end = buf.length): number {
  let c = 0xffffffff;
  for (let i = start; i < end; i++) {
    c = CRC_TABLE[(c ^ buf[i]) & 0xff] ^ (c >>> 8);
  }
  return (c ^ 0xffffffff) >>> 0;
}

// ---------------------------------------------------------------- chunks
function makeChunk(type: string, data: Buffer): Buffer {
  const out = Buffer.alloc(12 + data.length);
  out.writeUInt32BE(data.length, 0);
  out.write(type, 4, 4, "ascii");
  data.copy(out, 8);
  out.writeUInt32BE(crc32(out, 4, 8 + data.length), 8 + data.length);
  return out;
}

const PNG_SIG = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);

interface PngImage {
  width: number;
  height: number;
  // RGBA, 4 bytes per pixel, row-major. Alpha is kept exactly, even for
  // fully transparent pixels (their RGB is data, not to be discarded).
  rgba: Buffer;
}

// ---------------------------------------------------------------- decoder
function parseChunks(buf: Buffer): { type: string; data: Buffer }[] {
  if (buf.length < 8 || !buf.subarray(0, 8).equals(PNG_SIG)) {
    throw new Error("not a PNG file");
  }
  const chunks: { type: string; data: Buffer }[] = [];
  let off = 8;
  while (off + 8 <= buf.length) {
    const len = buf.readUInt32BE(off);
    const type = buf.toString("ascii", off + 4, off + 8);
    const data = buf.subarray(off + 8, off + 8 + len);
    if (data.length < len) throw new Error("truncated PNG chunk");
    chunks.push({ type, data: Buffer.from(data) });
    off += 12 + len;
    if (type === "IEND") break;
  }
  return chunks;
}

// Reverse a PNG row filter. `bpp` is bytes per pixel in the *filtered* data.
function unfilterRow(
  filter: number,
  row: Buffer,
  prev: Buffer | null,
  bpp: number,
): Buffer {
  const out = Buffer.alloc(row.length);
  for (let i = 0; i < row.length; i++) {
    const a = i >= bpp ? out[i - bpp] : 0;
    const b = prev ? prev[i] : 0;
    const c = prev && i >= bpp ? prev[i - bpp] : 0;
    let v = row[i];
    switch (filter) {
      case 0:
        break;
      case 1:
        v = (v + a) & 0xff;
        break;
      case 2:
        v = (v + b) & 0xff;
        break;
      case 3:
        v = (v + ((a + b) >> 1)) & 0xff;
        break;
      case 4: {
        const p = a + b - c;
        const pa = Math.abs(p - a);
        const pb = Math.abs(p - b);
        const pc = Math.abs(p - c);
        const pr = pa <= pb && pa <= pc ? a : pb <= pc ? b : c;
        v = (v + pr) & 0xff;
        break;
      }
      default:
        throw new Error(`unknown filter type ${filter}`);
    }
    out[i] = v;
  }
  return out;
}

function decodePng(buf: Buffer): PngImage {
  const chunks = parseChunks(buf);
  const ihdr = chunks.find((c) => c.type === "IHDR");
  if (!ihdr) throw new Error("missing IHDR");
  const width = ihdr.data.readUInt32BE(0);
  const height = ihdr.data.readUInt32BE(4);
  const bitDepth = ihdr.data[8];
  const colorType = ihdr.data[9];
  const interlace = ihdr.data[12];
  if (bitDepth !== 8) throw new Error(`unsupported bit depth ${bitDepth}`);
  if (interlace !== 0) throw new Error("interlaced PNG not supported");

  const palette: Buffer | null =
    chunks.find((c) => c.type === "PLTE")?.data ?? null;
  const trns: Buffer | null =
    chunks.find((c) => c.type === "tRNS")?.data ?? null;
  const idat = Buffer.concat(
    chunks.filter((c) => c.type === "IDAT").map((c) => c.data),
  );
  const raw = inflateSync(idat);

  // Bytes per pixel in the raw scanlines, by colour type.
  const channels: Record<number, number> = { 0: 1, 2: 3, 3: 1, 4: 2, 6: 4 };
  const ch = channels[colorType];
  if (ch === undefined) throw new Error(`unsupported colour type ${colorType}`);
  const stride = width * ch;
  if (raw.length !== height * (stride + 1)) {
    throw new Error("unexpected inflated data length");
  }

  const rgba = Buffer.alloc(width * height * 4);
  let prev: Buffer | null = null;
  for (let y = 0; y < height; y++) {
    const filter = raw[y * (stride + 1)];
    const row = raw.subarray(y * (stride + 1) + 1, (y + 1) * (stride + 1));
    const line = unfilterRow(filter, Buffer.from(row), prev, ch);
    prev = line;
    for (let x = 0; x < width; x++) {
      const o = (y * width + x) * 4;
      const s = x * ch;
      switch (colorType) {
        case 0: {
          const g = line[s];
          rgba[o] = g; rgba[o + 1] = g; rgba[o + 2] = g;
          rgba[o + 3] = trns && g < trns.length ? trns[g] : 255;
          break;
        }
        case 2:
          rgba[o] = line[s]; rgba[o + 1] = line[s + 1]; rgba[o + 2] = line[s + 2];
          rgba[o + 3] = 255;
          break;
        case 3: {
          if (!palette) throw new Error("palette PNG without PLTE");
          const idx = line[s];
          rgba[o] = palette[idx * 3];
          rgba[o + 1] = palette[idx * 3 + 1];
          rgba[o + 2] = palette[idx * 3 + 2];
          rgba[o + 3] = trns && idx < trns.length ? trns[idx] : 255;
          break;
        }
        case 4: {
          const g = line[s];
          rgba[o] = g; rgba[o + 1] = g; rgba[o + 2] = g;
          rgba[o + 3] = line[s + 1];
          break;
        }
        case 6:
          rgba[o] = line[s]; rgba[o + 1] = line[s + 1];
          rgba[o + 2] = line[s + 2]; rgba[o + 3] = line[s + 3];
          break;
      }
    }
  }
  return { width, height, rgba };
}

// ---------------------------------------------------------------- encoder
// Apply one PNG filter to a row. `bpp` is bytes per pixel.
function filterRow(
  type: number,
  row: Buffer,
  prev: Buffer | null,
  bpp: number,
): Buffer {
  const out = Buffer.alloc(row.length);
  for (let i = 0; i < row.length; i++) {
    const a = i >= bpp ? row[i - bpp] : 0;
    const b = prev ? prev[i] : 0;
    const c = prev && i >= bpp ? prev[i - bpp] : 0;
    let v: number;
    switch (type) {
      case 0:
        v = row[i];
        break;
      case 1:
        v = (row[i] - a) & 0xff;
        break;
      case 2:
        v = (row[i] - b) & 0xff;
        break;
      case 3:
        v = (row[i] - ((a + b) >> 1)) & 0xff;
        break;
      case 4: {
        const p = a + b - c;
        const pa = Math.abs(p - a);
        const pb = Math.abs(p - b);
        const pc = Math.abs(p - c);
        const pr = pa <= pb && pa <= pc ? a : pb <= pc ? b : c;
        v = (row[i] - pr) & 0xff;
        break;
      }
      default:
        throw new Error("bad filter");
    }
    out[i] = v;
  }
  return out;
}

// Score a filtered row: sum of |signed byte| — small means predictable.
function scoreFiltered(row: Buffer): number {
  let s = 0;
  for (let i = 0; i < row.length; i++) {
    const v = row[i];
    s += v < 128 ? v : 256 - v;
  }
  return s;
}

// Pick, per row, the filter with the lowest score. Cheap and effective:
// trying all 5 filters per row costs one extra pass but is far faster than
// running zlib several times, and it is fully deterministic.
function encodeScanlines(
  rows: Buffer[],
  bpp: number,
): Buffer {
  const parts: Buffer[] = [];
  let prev: Buffer | null = null;
  for (const row of rows) {
    let bestType = 0;
    let best: Buffer | null = null;
    let bestScore = Infinity;
    for (let t = 0; t <= 4; t++) {
      const f = filterRow(t, row, prev, bpp);
      const sc = scoreFiltered(f);
      if (sc < bestScore) {
        bestScore = sc;
        bestType = t;
        best = f;
      }
    }
    parts.push(Buffer.from([bestType]), best!);
    prev = row;
  }
  return Buffer.concat(parts);
}

interface Candidate {
  colorType: number;
  // bpp in the encoded scanlines.
  bpp: number;
  rows: Buffer[];
  palette?: Buffer;
  trns?: Buffer;
}

// Analyse the decoded image once and build every applicable candidate.
function buildCandidates(img: PngImage): Candidate[] {
  const { width, height, rgba } = img;
  const n = width * height;
  let allOpaque = true;
  let allGrey = true;
  const paletteMap = new Map<number, number>();
  const paletteColors: number[] = [];
  let paletteOk = true;

  for (let i = 0; i < n; i++) {
    const r = rgba[i * 4];
    const g = rgba[i * 4 + 1];
    const b = rgba[i * 4 + 2];
    const a = rgba[i * 4 + 3];
    if (a !== 255) allOpaque = false;
    if (r !== g || g !== b) allGrey = false;
    if (paletteOk) {
      const key = (r << 24) | (g << 16) | (b << 8) | a;
      if (!paletteMap.has(key)) {
        if (paletteColors.length >= 256) {
          paletteOk = false;
        } else {
          paletteMap.set(key, paletteColors.length);
          paletteColors.push(key);
        }
      }
    }
  }

  const candidates: Candidate[] = [];

  if (paletteOk) {
    const rows: Buffer[] = [];
    const pal = Buffer.alloc(paletteColors.length * 3);
    const trns = Buffer.alloc(paletteColors.length);
    let needTrns = false;
    for (let i = 0; i < paletteColors.length; i++) {
      const key = paletteColors[i];
      pal[i * 3] = (key >>> 24) & 0xff;
      pal[i * 3 + 1] = (key >>> 16) & 0xff;
      pal[i * 3 + 2] = (key >>> 8) & 0xff;
      trns[i] = key & 0xff;
      if (trns[i] !== 255) needTrns = true;
    }
    for (let y = 0; y < height; y++) {
      const row = Buffer.alloc(width);
      for (let x = 0; x < width; x++) {
        const i = y * width + x;
        const key =
          (rgba[i * 4] << 24) |
          (rgba[i * 4 + 1] << 16) |
          (rgba[i * 4 + 2] << 8) |
          rgba[i * 4 + 3];
        row[x] = paletteMap.get(key)!;
      }
      rows.push(row);
    }
    candidates.push({
      colorType: 3,
      bpp: 1,
      rows,
      palette: pal,
      trns: needTrns ? trns : undefined,
    });
  }

  if (allGrey && allOpaque) {
    const rows: Buffer[] = [];
    for (let y = 0; y < height; y++) {
      const row = Buffer.alloc(width);
      for (let x = 0; x < width; x++) row[x] = rgba[(y * width + x) * 4];
      rows.push(row);
    }
    candidates.push({ colorType: 0, bpp: 1, rows });
  } else if (allGrey) {
    const rows: Buffer[] = [];
    for (let y = 0; y < height; y++) {
      const row = Buffer.alloc(width * 2);
      for (let x = 0; x < width; x++) {
        const i = y * width + x;
        row[x * 2] = rgba[i * 4];
        row[x * 2 + 1] = rgba[i * 4 + 3];
      }
      rows.push(row);
    }
    candidates.push({ colorType: 4, bpp: 2, rows });
  }

  if (allOpaque) {
    const rows: Buffer[] = [];
    for (let y = 0; y < height; y++) {
      const row = Buffer.alloc(width * 3);
      for (let x = 0; x < width; x++) {
        const i = y * width + x;
        row[x * 3] = rgba[i * 4];
        row[x * 3 + 1] = rgba[i * 4 + 1];
        row[x * 3 + 2] = rgba[i * 4 + 2];
      }
      rows.push(row);
    }
    candidates.push({ colorType: 2, bpp: 3, rows });
  }

  // RGBA always applies; it is the fallback.
  {
    const rows: Buffer[] = [];
    for (let y = 0; y < height; y++) {
      rows.push(Buffer.from(rgba.subarray(y * width * 4, (y + 1) * width * 4)));
    }
    candidates.push({ colorType: 6, bpp: 4, rows });
  }

  return candidates;
}

function encodeCandidate(img: PngImage, cand: Candidate): Buffer {
  const filtered = encodeScanlines(cand.rows, cand.bpp);
  // Two deterministic zlib attempts: the default strategy and the filtered
  // strategy (tuned for filtered data). Keep whichever stream is smaller.
  // Both use level 9, so the result stays deterministic.
  const plain = deflateSync(filtered, { level: 9 });
  const filteredStrategy = deflateSync(filtered, {
    level: 9,
    strategy: zlibConstants.Z_FILTERED,
  });
  const compressed =
    filteredStrategy.length < plain.length ? filteredStrategy : plain;
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(img.width, 0);
  ihdr.writeUInt32BE(img.height, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = cand.colorType;
  ihdr[10] = 0; // compression
  ihdr[11] = 0; // filter method
  ihdr[12] = 0; // no interlace
  const parts: Buffer[] = [PNG_SIG, makeChunk("IHDR", ihdr)];
  if (cand.palette) parts.push(makeChunk("PLTE", cand.palette));
  if (cand.trns) parts.push(makeChunk("tRNS", cand.trns));
  parts.push(makeChunk("IDAT", compressed));
  parts.push(makeChunk("IEND", Buffer.alloc(0)));
  return Buffer.concat(parts);
}

function reencodePng(buf: Buffer): Buffer {
  const img = decodePng(buf);
  let best: Buffer | null = null;
  for (const cand of buildCandidates(img)) {
    const out = encodeCandidate(img, cand);
    if (best === null || out.length < best.length) best = out;
  }
  return best!;
}

// ---------------------------------------------------------------- main
function collectPngs(dir: string): string[] {
  const found: string[] = [];
  const walk = (d: string) => {
    for (const entry of fs.readdirSync(d, { withFileTypes: true })) {
      const p = path.join(d, entry.name);
      if (entry.isDirectory()) walk(p);
      else if (entry.isFile() && entry.name.toLowerCase().endsWith(".png")) {
        found.push(p);
      }
    }
  };
  walk(dir);
  return found.sort();
}

function main(): void {
  const inputDir = process.env.MAKEFUN_INPUT_DIR ?? "/input";
  const outputDir = process.env.MAKEFUN_OUTPUT_DIR ?? "/output";
  if (!fs.existsSync(inputDir)) {
    console.error(`input directory not found: ${inputDir}`);
    process.exit(1);
  }
  const files = collectPngs(inputDir);
  if (files.length === 0) {
    console.error(`no PNG files found under ${inputDir}`);
    process.exit(1);
  }
  for (const file of files) {
    const rel = path.relative(inputDir, file);
    const outPath = path.join(outputDir, rel);
    fs.mkdirSync(path.dirname(outPath), { recursive: true });
    const input = fs.readFileSync(file);
    const output = reencodePng(input);
    fs.writeFileSync(outPath, output);
    console.log(`${rel}: ${input.length} -> ${output.length} bytes`);
  }
}

main();
