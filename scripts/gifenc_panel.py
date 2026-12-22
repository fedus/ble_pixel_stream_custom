"""Panel-friendly GIF89a encoder for cheap LED matrix firmware.

Same interface as gifenc.write_gif, but the output is deliberately
"boring" for small embedded LZW decoders:

  - always a 256-entry global color table (min code size 8)
  - code width is FIXED at 9 bits: the dictionary is reset with a clear
    code whenever it would grow past 511 entries, so no width bumps
    (the classic embedded-decoder bug trigger) ever occur
  - disposal method "keep" (1), no transparency
  - full-frame image descriptors, no interlacing, 255-byte sub-blocks

Concessions vs maximum compression: file size grows roughly 30-60 %.
"""

import struct

MAX_CODE = 511          # highest code that fits 9 bits
CLEAR_AT = 512          # reset the dictionary before next_code reaches this
MCS = 8                 # min code size -> 256-color palette
CODE_SIZE = 9           # fixed


def _lzw_encode(indices):
    clear_code = 1 << MCS            # 256
    eoi_code = clear_code + 1        # 257
    next_code = eoi_code + 1         # 258
    dict_ = {}

    out_bits = []

    def emit(code):
        assert code <= MAX_CODE, "code %d exceeds 9 bits" % code
        for i in range(CODE_SIZE):
            out_bits.append((code >> i) & 1)

    def reset_table():
        nonlocal next_code
        next_code = eoi_code + 1
        dict_.clear()

    emit(clear_code)
    reset_table()
    cur = None
    n_resets = 0
    for sym in indices:
        if cur is None:
            cur = (sym,)
            continue
        cand = cur + (sym,)
        if cand in dict_:
            cur = cand
            continue
        # output code for cur
        if len(cur) == 1:
            emit(cur[0])
        else:
            emit(dict_[cur])
        # grow the dictionary; cap it so the code width never changes
        if next_code >= CLEAR_AT:
            emit(clear_code)
            reset_table()
            n_resets += 1
        else:
            dict_[cand] = next_code
            next_code += 1
        cur = (sym,)
    if cur is not None:
        if len(cur) == 1:
            emit(cur[0])
        else:
            emit(dict_[cur])
    emit(eoi_code)

    data = bytearray()
    b = 0
    n = 0
    for bit in out_bits:
        b |= bit << n
        n += 1
        if n == 8:
            data.append(b)
            b = 0
            n = 0
    if n:
        data.append(b)
    return bytes(data), n_resets


def _chunk(data, size=255):
    out = bytearray()
    for i in range(0, len(data), size):
        chunk = data[i:i + size]
        out.append(len(chunk))
        out.extend(chunk)
    out.append(0)
    return bytes(out)


def write_gif(path, frames, width, height, palette, delay_ms, loop=0):
    table = list(palette) + [(0, 0, 0)] * (256 - len(palette))

    buf = bytearray()
    buf += b"GIF89a"
    buf += struct.pack("<HH", width, height)
    buf.append(0x80 | (7 << 4) | 7)   # global color table, 256 entries
    buf += bytes([0, 0])              # bg index 0, aspect
    for rgb in table:
        buf += bytes(rgb)

    # netscape loop extension (standard form)
    buf += bytes([0x21, 0xFF, 0x0B]) + b"NETSCAPE2.0"
    buf += bytes([0x03, 0x01]) + struct.pack("<H", loop) + b"\x00"

    total_resets = 0
    for frame in frames:
        delay_units = max(2, int(round(delay_ms / 10)))
        # graphic control extension: disposal 1 (keep), no transparency
        buf += bytes([0x21, 0xF9, 0x04, 0x04])
        buf += struct.pack("<H", delay_units)
        buf += bytes([0x00, 0x00])
        # image descriptor: full frame, no local table, no interlace
        buf += bytes([0x2C])
        buf += struct.pack("<HHHH", 0, 0, width, height)
        buf += b"\x00"
        # pixel data: min code size 8, fixed 9-bit codes
        flat = [p for row in frame for p in row]
        buf += bytes([MCS])
        data, n_resets = _lzw_encode(flat)
        total_resets += n_resets
        buf += _chunk(data)

    buf += b"\x3B"
    with open(path, "wb") as fh:
        fh.write(bytes(buf))
    return total_resets
