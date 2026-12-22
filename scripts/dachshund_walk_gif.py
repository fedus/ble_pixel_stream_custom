#!/usr/bin/env python3
"""Dachshund walk-duration LED matrix animation (v3).

Renders a 64x16 animation for a BLE LED matrix panel, as an animated GIF
and/or as PNG frames for live streaming with the ble_pixel_stream
integration:
  - big flat-style pixel dachshunds (sample look: no outline, tan muzzle,
    floppy hanging ear, small dark eye, black background)
  - dogs run left -> right, progressively uncovering the walk time
  - big bold golden text with a diagonal 16-bit-style shimmer sweep
  - fade in / fade out, ~60 s loop

Usage:
    # frames for ble_pixel_stream.play (fps is stored in clip.json)
    dachshund_walk_gif.py --dogs jelly,peanut --minutes 90 \
        --png-dir /config/www/walk_frames --frames 500 --delay 120

    # GIF only (defaults: --frames 60 --delay 250)
    dachshund_walk_gif.py --dogs jelly --minutes 45 --out /tmp/walk.gif
"""

import argparse
import json
import os
import re
import shutil
import struct
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gifenc_panel import write_gif

W, H = 64, 16

# ---------------------------------------------------------------- palette
BODY = {"jelly": (146, 90, 34), "peanut": (186, 110, 52)}
LIGHT = {"jelly": (176, 116, 52), "peanut": (214, 140, 70)}
DARK = {"jelly": (104, 60, 22), "peanut": (138, 80, 34)}
MUZZLE = {"jelly": (214, 160, 90), "peanut": (228, 182, 112)}
EYE = (14, 10, 8)
EYELINER = (40, 22, 10)
NOSE = (24, 16, 10)
BLACK = (0, 0, 0)
GOLD = (198, 148, 44)
GOLD_L = (238, 192, 70)
GOLD_W = (255, 252, 230)
HEART = (214, 60, 70)

FADE_IN = [0.2, 0.4, 0.6, 0.8]
FADE_OUT = [0.8, 0.6, 0.4, 0.2, 0.1]


# ---------------------------------------------------------------- dog sprite
def dog_pixels(dog, frame):
    """Big flat-style dachshund, facing right, ~26x11, no outline."""
    p = {}

    def put(x, y, c):
        p[(x, y)] = c

    B, L, D, M = BODY[dog], LIGHT[dog], DARK[dog], MUZZLE[dog]

    # happy tail, curled up
    put(1, 2, D); put(0, 1, D); put(1, 1, D); put(2, 1, D)

    # rump + long low back, light topline
    for x in range(2, 18):
        put(x, 3, L if 4 <= x <= 15 else B)
    for x in range(2, 17):
        put(x, 4, B)
    for x in range(3, 16):
        put(x, 5, B)
        put(x, 6, B)
    # long-hair belly fringe
    for x in range(3, 16):
        put(x, 7, D)
    # chest / shoulder rise
    put(16, 3, B); put(17, 2, B); put(17, 3, B); put(16, 5, B); put(16, 6, B)
    put(15, 6, B); put(15, 7, B); put(16, 7, B)

    # head
    for x in range(18, 23):
        for y in range(1, 5):
            put(x, y, B)
    # floppy hanging ear (longer on Jelly)
    ear_bot = 5 if dog == "jelly" else 4
    for y in range(1, ear_bot + 1):
        put(18, y, D)
        put(19, y, D)
    # small dark eye; Jelly gets her eyeliner
    put(21, 2, EYE)
    if dog == "jelly":
        put(21, 1, EYELINER)
    # tan muzzle + dark nose
    for x in range(22, 25):
        put(x, 4, M)
    put(23, 3, M); put(24, 3, M)
    put(25, 3, NOSE); put(25, 4, NOSE)

    # legs: two gallop poses
    if frame == 0:  # gathered
        for x, y in [(4, 8), (5, 8), (13, 8), (14, 8), (15, 8)]:
            put(x, y, D)
        put(4, 9, B); put(14, 9, B)
    else:  # stretched
        for x, y in [(2, 8), (3, 9), (16, 8), (17, 9), (18, 9)]:
            put(x, y, D)
        put(1, 9, B); put(19, 9, B)
    return p


# ---------------------------------------------------------------- bold font
# 4x6 (M is 5 wide, I is 3 wide), drawn at 2x scale -> 8x12 glyphs.
FONT = {
    "0": ["0110", "1001", "1001", "1001", "1001", "0110"],
    "1": ["0010", "0110", "0010", "0010", "0010", "0111"],
    "2": ["1110", "0001", "0001", "0110", "0100", "1111"],
    "3": ["1110", "0001", "0110", "0001", "0001", "1110"],
    "4": ["1001", "1001", "1001", "1111", "0001", "0001"],
    "5": ["1111", "1000", "1110", "0001", "0001", "1110"],
    "6": ["0110", "1000", "1110", "1001", "1001", "0110"],
    "7": ["1111", "0001", "0010", "0100", "0100", "0100"],
    "8": ["0110", "1001", "0110", "1001", "1001", "0110"],
    "9": ["0110", "1001", "1001", "0111", "0001", "0110"],
    "H": ["1001", "1001", "1111", "1001", "1001", "1001"],
    "M": ["10001", "11011", "10101", "10001", "10001", "10001"],
    "I": ["111", "010", "010", "010", "010", "111"],
    "N": ["1001", "1101", "1011", "1001", "1001", "1001"],
    " ": ["00", "00", "00", "00", "00", "00"],
}
SCALE = 2
TEXT_OY = 2


def text_label(minutes):
    if minutes >= 100:
        return "%dH%02d" % (minutes // 60, minutes % 60)
    return "%d MIN" % minutes


def text_pixels(label):
    """Glyph pixels at 2x scale, then dilated by 1 px in both axes so every
    stroke is 3 px thick (extra-bold). Origin (0,0)."""
    pts = set()
    x = 0
    for ch in label:
        rows = FONT[ch]
        gw = len(rows[0])
        for gy in range(6):
            for gx in range(gw):
                if rows[gy][gx] == "1":
                    for sy in range(SCALE):
                        for sx in range(SCALE):
                            pts.add((x + gx * SCALE + sx, gy * SCALE + sy))
        x += gw * SCALE + SCALE
    dil = set(pts)
    for (px, py) in pts:
        dil.add((px + 1, py))
        dil.add((px, py + 1))
        dil.add((px + 1, py + 1))
    return dil


def text_width(label):
    if label not in text_width.cache:
        text_width.cache[label] = max(px for (px, py) in text_pixels(label)) + 1
    return text_width.cache[label]


text_width.cache = {}


# ---------------------------------------------------------------- scene
DOG_BASE_Y = 5      # sprite row 0 lands here (paws reach row 14)
RUN_SPEED = 4
RUN_START = -20     # head peeks in during the fade-in
DOG_OFFSET = 30     # trailing dog distance


def render_frame(dogs, label, tw, ox, phase, t, both):
    """Return grid H x W of exact RGB colors."""
    grid = [[BLACK] * W for _ in range(H)]

    if phase == "run":
        lead_dx = RUN_START + RUN_SPEED * t
        reveal = min(lead_dx, W)  # columns left of the lead dog's tail
    else:
        lead_dx = None
        reveal = W

    # label text (bold, 3px strokes), revealed during run, shimmering in hold
    if phase in ("run", "hold"):
        if phase == "hold":
            period = tw + 20
            pos = (t * 3) % period - 6
        else:
            pos = None
        for (px, py) in text_pixels(label):
            px += ox
            py += TEXT_OY
            if px >= reveal or px < 0 or px >= W:
                continue
            if pos is None:
                grid[py][px] = GOLD
            else:
                d = px + py
                if pos - 1 <= d <= pos + 2:
                    grid[py][px] = GOLD_W
                elif pos - 5 <= d < pos - 1:
                    grid[py][px] = GOLD_L
                else:
                    grid[py][px] = GOLD

    # dogs (drawn over the text)
    if phase == "run":
        poses = [("lead", lead_dx, dogs[0])]
        if len(dogs) > 1:
            poses.append(("trail", lead_dx - DOG_OFFSET, dogs[1]))
        # draw trailing first so the lead dog is in front on overlap
        for role, dx, dog in reversed(poses):
            frame = t % 2
            sp = dog_pixels(dog, frame)
            base_y = DOG_BASE_Y + (1 if frame == 0 else 0)
            for (sx, sy), c in sp.items():
                px, py = dx + sx, base_y + sy
                if 0 <= px < W and 0 <= py < H:
                    grid[py][px] = c

    return grid


def motion_frames(both):
    """Frames of the run phase: t = 0 .. first t at which every dog is fully
    off-screen (that last frame shows the finished label and no dog)."""
    t = 0
    while True:
        lead = RUN_START + RUN_SPEED * t
        last = lead - (DOG_OFFSET if both else 0)
        if last >= W:
            return t + 1
        t += 1


CLIP_META = "clip.json"


def _is_clip_file(fn):
    return fn == CLIP_META or re.match(r"frame_\d{4,}\.png$", fn) is not None


def drop_old_frames(png_dir):
    """Remove the previous clip FIRST, so a render that fails part-way can
    never leave a stale clip (wrong dogs/duration) to be streamed later."""
    if os.path.isdir(png_dir):
        for fn in os.listdir(png_dir):
            if _is_clip_file(fn):
                os.unlink(os.path.join(png_dir, fn))


def publish_frames(frames_rgb, png_dir, meta, indexed=False):
    """Write the frames (+ clip.json) to a temp dir, then move it into place
    in one rename, so a stream started meanwhile never sees a half-written
    clip."""
    png_dir = os.path.abspath(png_dir)
    tmp = png_dir.rstrip(os.sep) + ".new"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    for i, g in enumerate(frames_rgb):
        write_png(os.path.join(tmp, "frame_%04d.png" % i), g, indexed)
    with open(os.path.join(tmp, CLIP_META), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=1)
    try:
        if os.path.isdir(png_dir):
            os.rmdir(png_dir)          # only succeeds when empty
    except OSError:
        pass
    try:
        os.rename(tmp, png_dir)        # atomic: dir appears fully populated
    except OSError:
        # png_dir holds other files: fall back to moving the frames in
        os.makedirs(png_dir, exist_ok=True)
        for fn in sorted(os.listdir(tmp)):
            os.replace(os.path.join(tmp, fn), os.path.join(png_dir, fn))
        shutil.rmtree(tmp, ignore_errors=True)


def png_bytes(grid, indexed=False):
    """Encode an RGB pixel grid as PNG (pure stdlib).

    indexed=True writes a palette PNG (colour type 3) when the frame has at
    most 256 colours: ~12 % smaller, so most 64x16 frames fit in ONE 244-byte
    BLE write instead of two. Whether a panel's firmware decodes palette
    PNGs has to be tried on the panel.
    """
    def chunk(typ, data):
        return (struct.pack(">I", len(data)) + typ + data
                + struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF))

    palette = {}
    if indexed:
        for row in grid:
            for c in row:
                palette.setdefault(c, len(palette))
    if indexed and len(palette) <= 256:
        raw = b"".join(b"\x00" + bytes(palette[c] for c in row) for row in grid)
        head = (chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 3, 0, 0, 0))
                + chunk(b"PLTE", b"".join(bytes(c) for c in palette)))
    else:
        raw = b"".join(b"\x00" + b"".join(bytes(c) for c in row) for row in grid)
        head = chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0))
    return (b"\x89PNG\r\n\x1a\n" + head + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def write_png(path, grid, indexed=False):
    with open(path, "wb") as fh:
        fh.write(png_bytes(grid, indexed))


def apply_fade(grid, factor):
    if factor >= 1.0:
        return grid
    out = []
    for row in grid:
        r = []
        for c in row:
            if c == BLACK:
                r.append(c)
            else:
                r.append(tuple(max(0, int(v * factor + 0.5)) for v in c))
        out.append(r)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dogs", required=True, help="comma list: jelly,peanut")
    ap.add_argument("--minutes", type=int, required=True)
    ap.add_argument("--out", default=None,
                    help="write an animated GIF here (optional with --png-dir)")
    ap.add_argument("--frames", type=int, default=60)
    ap.add_argument("--delay", type=int, default=250)
    ap.add_argument("--fade", choices=["on", "off"], default="on",
                    help="fade in from / out to black (off for panel debugging)")
    ap.add_argument("--allow-truncate", action="store_true",
                    help="keep exactly --frames frames even if that cuts the "
                         "clip short (test/debug only)")
    ap.add_argument("--png-dir", default=None,
                    help="write frames as PNG files (+ clip.json with the "
                         "fps) to this directory, for ble_pixel_stream.play")
    ap.add_argument("--png-mode", choices=["rgb", "indexed"], default="rgb",
                    help="PNG frame format; 'indexed' is smaller (fewer BLE "
                         "writes) but untested on panel firmware")
    args = ap.parse_args()
    if not args.out and not args.png_dir:
        ap.error("give --out (GIF), --png-dir (frames for streaming) or both")
    if args.frames < 1:
        ap.error("--frames must be at least 1")
    if not 10 <= args.delay <= 2000:
        ap.error("--delay must be 10..2000 ms (got %d)" % args.delay)

    dogs = [d.strip().lower() for d in args.dogs.split(",") if d.strip()]
    for d in dogs:
        if d not in BODY:
            ap.error("unknown dog: %s" % d)
    both = len(dogs) > 1

    if not 0 <= args.minutes <= 5999:
        ap.error("--minutes must be 0..5999 (got %d)" % args.minutes)
    label = text_label(args.minutes)
    tw = text_width(label)
    if tw > W:
        ap.error("label %r is %d px wide, panel is %d" % (label, tw, W))
    ox = (W - tw) // 2

    if args.png_dir:
        drop_old_frames(args.png_dir)

    # phase lengths. The run phase is ONE continuous motion: the first
    # len(FADE_IN) of its frames are simply drawn dimmed (so the dog does not
    # restart after the fade-in), and it ends with every dog off-screen.
    fades_in = FADE_IN if args.fade == "on" else []
    fades_out = FADE_OUT if args.fade == "on" else []
    n_run = motion_frames(both)
    n_hold = max(1, args.frames - n_run - len(fades_out))
    if not args.allow_truncate and n_run + n_hold + len(fades_out) > args.frames:
        print("note: %d frames are too few for this clip; using %d so it can finish"
              % (args.frames, n_run + n_hold + len(fades_out)))

    frames_rgb = []
    for t in range(n_run):
        g = render_frame(dogs, label, tw, ox, "run", t, both)
        if t < len(fades_in):
            g = apply_fade(g, fades_in[t])
        frames_rgb.append(g)
    for t in range(n_hold):
        frames_rgb.append(render_frame(dogs, label, tw, ox, "hold", t, both))
    base = frames_rgb[-1]
    for f in fades_out:
        frames_rgb.append(apply_fade(base, f))
    if args.allow_truncate:
        frames_rgb = frames_rgb[: args.frames]

    # build palette from exact colors
    palette = []
    index = {}
    for g in frames_rgb:
        for row in g:
            for c in row:
                if c not in index:
                    index[c] = len(palette)
                    palette.append(c)
    if len(palette) > 256:
        raise SystemExit("palette overflow: %d colors" % len(palette))

    if args.out:
        frames_idx = [[[index[c] for c in row] for row in g] for g in frames_rgb]
        write_gif(args.out, frames_idx, W, H, palette, args.delay, loop=0)
        print("wrote %s" % args.out)

    if args.png_dir:
        meta = {
            "fps": round(1000.0 / args.delay, 3),
            "frames": len(frames_rgb),
            "dogs": dogs,
            "minutes": args.minutes,
            "png_mode": args.png_mode,
        }
        publish_frames(frames_rgb, args.png_dir, meta, args.png_mode == "indexed")
        print("wrote %d PNG frames to %s (%.2f fps)"
              % (len(frames_rgb), args.png_dir, meta["fps"]))
    print("%d frames, %d colors, label=%r, run=%d hold=%d, %.1f s"
          % (len(frames_rgb), len(palette), label, n_run, n_hold,
             len(frames_rgb) * args.delay / 1000.0))


if __name__ == "__main__":
    main()
