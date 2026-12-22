"""iPixel Color BLE protocol helpers.

Mirror of the wire format used by pypixelcolor / go-ipxl, verified against
github.com/akandr/ble-led-panel measurements:

  - simple commands: [LEN(2) LE][CMD(2) LE][DATA...]  (LEN counts all bytes)
  - data commands:   [PREFIX(2) LE][TYPE(2)][OPT(1)][SIZE(4) LE]
                     [CRC32(4) LE][TAIL(2)][CHUNK...]
  - chunks of <= 244 bytes are written to FA02 (write-without-response is
    fine); the firmware ACKs each 12 KB window with a 5-byte FA03
    notification starting 0x05 whose byte 4 is 0/1 (window) or 3 (final)
"""

import asyncio
import binascii
import struct

WRITE_UUID = "0000fa02-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID = "0000fa03-0000-1000-8000-00805f9b34fb"

CHUNK_SIZE = 244
WINDOW_SIZE = 12 * 1024
# A frame whose ACK never arrives stalls the animation for this long; keep it
# short (a normal ACK takes well under a second) so one lost notification is
# a hiccup, not an 8 s freeze.
ACK_TIMEOUT = 2.0
# Simple commands (power, DIY mode, ...) are not reliably ACKed by the
# firmware; wait only briefly for them and proceed regardless.
ACK_TIMEOUT_SIMPLE = 1.0

TYPE_PNG = b"\x02\x00"

CMD_DIY_MODE = 0x0104
CMD_DEFAULT_MODE = 0x8003
CMD_POWER = 0x0107


def build_simple_command(cmd, data=b""):
    """[LEN(2)][CMD(2)][DATA...] -- LEN counts the whole frame."""
    payload = bytes(data)
    frame = struct.pack("<H", cmd) + payload
    return struct.pack("<H", 2 + len(frame)) + frame


def build_data_windows(png_bytes, save_slot=0):
    """PNG data command split into 12 KB windows (type 0x0002)."""
    size = struct.pack("<I", len(png_bytes))
    crc = struct.pack("<I", binascii.crc32(png_bytes) & 0xFFFFFFFF)
    tail = bytes([0x00, save_slot])
    windows = []
    pos = 0
    first = True
    while pos < len(png_bytes):
        end = min(pos + WINDOW_SIZE, len(png_bytes))
        opt = b"\x00" if first else b"\x02"
        frame = TYPE_PNG + opt + size + crc + tail + png_bytes[pos:end]
        windows.append(struct.pack("<H", 2 + len(frame)) + frame)
        first = False
        pos = end
    return windows


class AckManager:
    """Tracks per-window / final ACK notifications from FA03."""

    def __init__(self):
        self.window_event = asyncio.Event()
        self.final_event = asyncio.Event()

    def reset(self):
        self.window_event.clear()
        self.final_event.clear()

    def handler(self, _char, data: bytes):
        if not data or data[0] != 0x05 or len(data) < 5:
            return
        status = data[4]
        if status in (0, 1):
            self.window_event.set()
        elif status == 3:
            self.window_event.set()
            self.final_event.set()
