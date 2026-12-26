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
import datetime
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
SHIMMER_SPEED = 3   # px per frame along the diagonal
SHIMMER_GAP = 18    # px of quiet between two sweeps

# christmas palette (kept moderate: white is very bright on the panel)
SNOW_GROUND = (120, 130, 150)
SNOW_GROUND_L = (170, 180, 200)
FLAKE_FAR = (70, 76, 92)
FLAKE_NEAR = (190, 200, 222)
SNOWMAN = (175, 185, 205)
SNOWMAN_S = (110, 118, 138)
CARROT = (230, 110, 20)
HAT = (170, 24, 30)
SCARF = (30, 120, 50)
STICK = (90, 56, 26)
PINE = (16, 92, 34)
PINE_L = (36, 132, 52)
TRUNK = (96, 58, 26)
STAR = (255, 214, 60)
STAR_D = (170, 130, 30)
LIGHTS = [(220, 40, 40), (60, 110, 255), (255, 190, 40), (200, 60, 200)]
GOLD_D = (140, 100, 26)

# local sprites: one char per pixel, "." = transparent
TREE = [            # 7 x 14, screen rows 1..14 (ground at 15)
    "...*...",
    "...g...",
    "..gGg..",
    "..gGG..",
    ".ggGGg.",
    "..gGG..",
    ".ggGGg.",
    "gggGGGs",
    ".ggGGg.",
    "gggGGGg",
    "sggGGGs",
    "...t...",
    "...t...",
    "...t...",
]
TREE_LIGHTS = [(3, 3), (4, 5), (1, 6), (5, 7), (2, 8), (4, 9), (1, 10), (5, 10)]
SNOWMAN_SPRITE = [  # 9 x 12, screen rows 3..14
    "...hhh...",
    "..hhhhh..",
    "..wwwWw..",
    "..wewew>.",
    "..wwwWw..",
    "..cccc...",
    "a.wwwWww.",
    ".awwbWwwa",
    "..wwwWww.",
    ".wwwbWwWw",
    ".wwwwWwWw",
    "..wwwWw..",
]
SNOWMAN_COLORS = {"h": HAT, "w": SNOWMAN, "W": SNOWMAN_S, "e": BLACK, "b": (40, 40, 50),
                  ">": CARROT, "c": SCARF, "a": STICK}

# christmas layout, in world x (the camera pans from 0 to CAM_END)
CAM_END = 48
TREE_WX = CAM_END          # tree ends up at screen x 0..6
SNOWMAN_WX = 24
TEXT_LEFT = 8              # text area right of the tree: screen x 8..63
DRIFTS = [(-6, 3), (10, 2), (19, 4), (36, 3), (58, 2), (70, 3), (90, 2), (104, 3)]


# ---- finale: the camera tilts up into the night sky, Santa flies by
SKY = 16                   # rows of sky above the scene (the tilt range)
TILT = [1, 2, 4, 6, 9, 11, 13, 14, 15, 16]   # eased camera rise per frame
SANTA_SPEED = 4            # px per frame
SANTA_LEAD = 3             # Santa enters this many frames before the tilt ends
SANTA_WIDTH = 13 + 1 + 11 + 9   # sleigh, gap, deer, gap, deer
MOON = (230, 222, 160)
MOON_D = (120, 116, 84)
SKY_STAR = (150, 150, 120)
SANTA_RED = (210, 30, 34)
SLEIGH = (170, 20, 28)
SLEIGH_TRIM = (230, 170, 40)
SKIN = (240, 180, 140)
BEARD = (225, 230, 240)
SACK = (130, 84, 40)
DEER = (130, 80, 40)
DEER_D = (90, 54, 26)
ANTLER = (190, 150, 96)
REIN = (200, 150, 40)
NOSE_ON = (255, 40, 30)
NOSE_OFF = (120, 20, 16)
DUST = [(255, 236, 150), (220, 180, 70), (150, 110, 40), (90, 66, 26)]

MOON_SPRITE = [
    ".mmm.",
    "mmm..",
    "mm...",
    "mmm..",
    ".mmm.",
]
SKY_STARS = [(4, 2), (13, 6), (21, 1), (30, 4), (38, 9), (45, 2), (60, 8), (8, 11), (26, 12),
             (50, 12), (34, 1), (57, 14)]
# sleigh with Santa and his sack, facing right; 13 x 8
SLEIGH_SPRITE = [
    "....wRR......",
    "kk...RR......",
    "kkk..sw......",
    "kkkRRwww.....",
    "TTTTTTTTTT...",
    "SSSSSSSSSS...",
    ".SSSSSSSS....",
    "rrrrrrrrrrrr.",
]
SLEIGH_COLORS = {"w": BEARD, "R": SANTA_RED, "s": SKIN, "k": SACK, "T": SLEIGH_TRIM,
                 "S": SLEIGH, "r": SLEIGH_TRIM}
# reindeer facing right, two gallop poses; 9 x 7, "n" = nose
DEER_SPRITES = [
    [
        ".......a.",
        "......a.a",
        "......ddn",
        "......dd.",
        ".dddddddd",
        "dddddddd.",
        "d.D...D.d",
    ],
    [
        ".......a.",
        "......a.a",
        "......ddn",
        "......dd.",
        ".dddddddd",
        "dddddddd.",
        ".D.d.dD..",
    ],
]


def _hash(*v):
    """Small deterministic integer hash (no random module: same clip every run)."""
    h = 2166136261
    for x in v:
        h = ((h ^ (x & 0xFFFFFFFF)) * 16777619) & 0xFFFFFFFF
    return h


class Scene:
    """Everything that stays fixed for one clip."""

    def __init__(self, dogs, label, christmas, santa=True):
        self.dogs = dogs
        self.both = len(dogs) > 1
        self.label = label
        self.christmas = christmas
        self.tw = text_width(label)
        if christmas:
            room = W - TEXT_LEFT
            if self.tw > room:
                raise ValueError("label %r is %d px wide, only %d px fit next to "
                                 "the tree" % (label, self.tw, room))
            self.text_wx = CAM_END + TEXT_LEFT + (room - self.tw) // 2
        else:
            self.text_wx = (W - self.tw) // 2
        raw = text_pixels(label)
        self.text = {(x + self.text_wx, y + TEXT_OY) for (x, y) in raw}
        # bevel: bottom/right stroke edges darker, top edges lighter
        self.text_shade = {}
        for (x, y) in self.text:
            if (x, y + 1) not in self.text:
                self.text_shade[(x, y)] = -1
            elif (x, y - 1) not in self.text:
                self.text_shade[(x, y)] = 1
        self.sweep_period = (self.tw + H) + SHIMMER_GAP
        # with the finale, christmas draws on a taller canvas (sky above the
        # scene) and shows a 16-row window of it that tilts up at the end
        self.santa = christmas and santa
        self.sky = SKY if self.santa else 0
        self.finale_start = None   # set by schedule()
        self.flakes = []
        n_far, n_near = (14, 4) if christmas else (0, 0)
        if self.sky:
            n_far, n_near = 26, 7
        for i in range(n_far + n_near):
            near = i >= n_far
            self.flakes.append({
                "x": _hash(i, 1) % W, "y": _hash(i, 2) % (20 + self.sky),
                "period": 2 if near else 3 + _hash(i, 3) % 2,  # frames per 1 px fall
                "sway": _hash(i, 4) % 4, "near": near,
            })

    # ---- motion
    def lead_wx(self, t):
        return RUN_START + RUN_SPEED * t

    def camera(self, t):
        if not self.christmas:
            return 0
        # pan while the lead dog crosses the snowman; stop just before the
        # dog reaches the text, so the reveal happens on a still scene
        return int(max(0, min(CAM_END, (self.lead_wx(t) + 8) * 0.75)))

    def finale_frames(self):
        """Frames of the tilt + Santa's flight (0 without the finale)."""
        if not self.santa:
            return 0
        return len(TILT) - SANTA_LEAD + self._flight_frames()

    def _flight_frames(self):
        # Rudolph's nose at the left edge -> sleigh and dust gone at the right
        return -(-(W + SANTA_WIDTH + 6) // SANTA_SPEED) + 1

    def schedule(self, finale_start):
        self.finale_start = finale_start

    def tilt(self, t):
        if not self.santa or self.finale_start is None or t < self.finale_start:
            return 0
        k = t - self.finale_start
        return TILT[k] if k < len(TILT) else SKY

    def run_frames(self):
        """First t at which every dog is off-screen, + 1."""
        t = 0
        while True:
            last = self.lead_wx(t) - (DOG_OFFSET if self.both else 0)
            if last - self.camera(t) >= W:
                return t + 1
            t += 1

    # ---- drawing
    def render(self, t):
        g = [[BLACK] * W for _ in range(H + self.sky)]
        cam = self.camera(t)
        if self.sky:
            self._night_sky(g, t)
        if self.christmas:
            self._flakes(g, t, cam, near=False)
            self._sprite(g, SNOWMAN_SPRITE, SNOWMAN_COLORS, SNOWMAN_WX - cam, 3)
            self._tree(g, t, TREE_WX - cam)
            self._drifts(g, cam)
        self._text(g, t, cam)
        self._dogs(g, t, cam)
        if self.christmas:
            self._ground(g, cam)
        if self.santa:
            self._santa(g, t)
        if self.christmas:
            self._flakes(g, t, cam, near=True)
        top = self.sky - self.tilt(t)
        return [row[:] for row in g[top:top + H]]

    def _put(self, g, x, y, c):
        """y in scene rows: 0..15 is the snowy scene, negative is the sky."""
        y += self.sky
        if 0 <= x < W and 0 <= y < len(g):
            g[y][x] = c

    def _night_sky(self, g, t):
        for i, (x, y) in enumerate(SKY_STARS):
            if (_hash(i, t // 3) % 4) != 0:  # twinkle
                self._put(g, x, y - SKY, SKY_STAR)
        self._sprite(g, MOON_SPRITE, {"m": MOON}, 52, 2 - SKY)
        self._put(g, 53, 3 - SKY, MOON_D)

    def _santa(self, g, t):
        if self.finale_start is None:
            return
        k = t - self.finale_start - len(TILT) + SANTA_LEAD
        if k < 0:
            return
        x = -SANTA_WIDTH + k * SANTA_SPEED
        bob = (0, 0, 1, 1)[(k // 2) % 4]
        y = 5 - SKY + bob - min(2, k // 10)   # a gentle climb
        # magic dust trailing behind the runners
        for age in range(1, 9):
            px = x - age * SANTA_SPEED + 1 + _hash(k, age) % 3
            py = y + 7 + (age // 3) - (_hash(age, k) % 2)
            self._put(g, px, py, DUST[min(len(DUST) - 1, age // 2)])
        self._sprite(g, SLEIGH_SPRITE, SLEIGH_COLORS, x, y)
        # two reindeer, Rudolph (blinking red nose) in front
        dx = x + len(SLEIGH_SPRITE[0]) + 1
        for i in range(2):
            pose = DEER_SPRITES[(k + i) % 2]
            nose = (NOSE_ON if (k // 2) % 2 == 0 else NOSE_OFF) if i == 1 else DEER_D
            self._sprite(g, pose, {"a": ANTLER, "d": DEER, "D": DEER_D, "n": nose},
                         dx + i * 11, y - 1 + (k + i) % 2)
        for rx in range(x + 10, dx + 12):  # reins
            if (rx - x) % 2 == 0:
                self._put(g, rx, y + 4, REIN)

    def _sprite(self, g, rows, colors, sx, sy):
        for y, row in enumerate(rows):
            for x, ch in enumerate(row):
                if ch != ".":
                    self._put(g, sx + x, sy + y, colors[ch])

    def _tree(self, g, t, sx):
        star = STAR if (t // 3) % 2 == 0 else STAR_D
        self._sprite(g, TREE, {"*": star, "g": PINE, "G": PINE_L, "t": TRUNK,
                               "s": SNOW_GROUND_L}, sx, 1)
        for i, (lx, ly) in enumerate(TREE_LIGHTS):
            c = LIGHTS[(i + t // 2) % len(LIGHTS)]
            if (_hash(i, t // 2) % 5) == 0:  # an occasional light is off
                c = PINE
            self._put(g, sx + lx, 1 + ly, c)

    def _drifts(self, g, cam):
        for wx, w in DRIFTS:
            for x in range(wx, wx + w):
                self._put(g, x - cam, 14, SNOW_GROUND)

    def _ground(self, g, cam):
        for x in range(W):
            wx = x + cam
            self._put(g, x, 15, SNOW_GROUND_L if _hash(wx, 7) % 9 == 0 else SNOW_GROUND)

    def _flakes(self, g, t, cam, near):
        for f in self.flakes:
            if f["near"] != near:
                continue
            y = (f["y"] + t // f["period"]) % (20 + self.sky) - 2 - self.sky
            sway = (0, 1, 1, 0, -1, -1)[(t // 2 + f["sway"]) % 6]
            depth = 2 if near else 3          # parallax: far flakes move less
            x = (f["x"] + sway - cam * 2 // depth) % W
            if y < 15:
                self._put(g, x, y, FLAKE_NEAR if near else FLAKE_FAR)

    def _text(self, g, t, cam):
        reveal = self.lead_wx(t)  # world x left of the lead dog's tail
        # the sweep runs the whole clip (run, hold and fade-out alike)
        pos = (t * SHIMMER_SPEED) % self.sweep_period - 4
        for (wx, y) in self.text:
            if wx >= reveal:
                continue
            x = wx - cam
            if not 0 <= x < W:
                continue
            d = (wx - self.text_wx) + (H - y) // 2 - pos
            if -1 <= d <= 1:
                c = GOLD_W
            elif -3 <= d <= 3:
                c = GOLD_L
            else:
                shade = self.text_shade.get((wx, y), 0)
                c = GOLD_D if shade < 0 else GOLD_L if shade > 0 and (d < -3 and d > -7) else GOLD
            # sparkle: a few glints that pop for one frame
            if _hash(wx, y, t) % 997 < 3:
                c = GOLD_W
            self._put(g, x, y, c)

    def _dogs(self, g, t, cam):
        lead = self.lead_wx(t)
        poses = [(lead, self.dogs[0])]
        if self.both:
            poses.append((lead - DOG_OFFSET, self.dogs[1]))
        pose = t % 2
        base_y = DOG_BASE_Y + (1 if pose == 0 else 0)
        # trailing dog first, so the lead dog is in front on overlap
        for wx, dog in reversed(poses):
            sx = wx - cam
            if sx > W or sx < -30:
                continue
            sp = dog_pixels(dog, pose)
            # 1 px black outline: keeps the dog apart from the gold text,
            # the tree and the snowman on a blurry real panel
            for (px, py) in sp:
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        if (px + dx, py + dy) not in sp:
                            self._put(g, sx + px + dx, base_y + py + dy, BLACK)
            for (px, py), c in sp.items():
                self._put(g, sx + px, base_y + py, c)
            if self.christmas and pose == 1:
                # snow kicked up behind the hind paws
                self._put(g, sx - 1, 14, SNOW_GROUND_L)
                self._put(g, sx - 2, 13, FLAKE_FAR)


CLIP_META = "clip.json"


def is_christmas_time(today=None):
    today = today or datetime.date.today()
    return (today.month == 12) or (today.month == 1 and today.day <= 6)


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
    ap.add_argument("--scene", choices=["auto", "plain", "christmas"], default="auto",
                    help="christmas: snow, a snowman and a tree; auto: christmas "
                         "from 1 December to 6 January, else plain")
    ap.add_argument("--santa", choices=["on", "off"], default="on",
                    help="christmas scene only: end with the camera tilting up "
                         "and Santa's sleigh flying across the sky")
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

    if not 0 <= args.minutes <= 5999:
        ap.error("--minutes must be 0..5999 (got %d)" % args.minutes)
    label = text_label(args.minutes)
    christmas = args.scene == "christmas" or (args.scene == "auto" and is_christmas_time())
    try:
        scene = Scene(dogs, label, christmas, santa=args.santa == "on")
    except ValueError as err:
        ap.error(str(err))
    if scene.tw > W:
        ap.error("label %r is %d px wide, panel is %d" % (label, scene.tw, W))

    if args.png_dir:
        drop_old_frames(args.png_dir)

    # ONE clock for the whole clip: dogs, shimmer, snow and lights keep
    # moving through the fade-in, the hold and the fade-out. The first
    # len(FADE_IN) frames are drawn dimmed, the last len(FADE_OUT) too.
    fades_in = FADE_IN if args.fade == "on" else []
    fades_out = FADE_OUT if args.fade == "on" else []
    n_run = scene.run_frames()
    n_finale = scene.finale_frames()
    # the time stays readable for at least ~3 s before anything else happens
    min_hold = max(1, -(-3000 // args.delay))
    n_hold = max(min_hold, args.frames - n_run - n_finale - len(fades_out))
    total = n_run + n_hold + n_finale + len(fades_out)
    if not args.allow_truncate and total > args.frames:
        print("note: %d frames are too few for this clip; using %d so it can finish"
              % (args.frames, total))
    scene.schedule(n_run + n_hold)
    if args.allow_truncate:
        total = min(total, args.frames)

    frames_rgb = []
    for t in range(total):
        g = scene.render(t)
        if t < len(fades_in):
            g = apply_fade(g, fades_in[t])
        elif t >= n_run + n_hold + n_finale:
            g = apply_fade(g, fades_out[t - n_run - n_hold - n_finale])
        frames_rgb.append(g)

    # build palette from exact colors
    palette = []
    index = {}
    for g in frames_rgb:
        for row in g:
            for c in row:
                if c not in index:
                    index[c] = len(palette)
                    palette.append(c)
    if args.out:
        gif_frames = frames_rgb
        step = 1
        while len(palette) > 256:
            # the fades multiply the colours; a GIF holds 256, so round the
            # channels a little (PNG frames keep the exact colours)
            step *= 2
            gif_frames = [[[tuple(min(255, v // step * step) for v in c) for c in row]
                           for row in g] for g in frames_rgb]
            palette, index = [], {}
            for g in gif_frames:
                for row in g:
                    for c in row:
                        if c not in index:
                            index[c] = len(palette)
                            palette.append(c)
        frames_idx = [[[index[c] for c in row] for row in g] for g in gif_frames]
        write_gif(args.out, frames_idx, W, H, palette, args.delay, loop=0)
        print("wrote %s" % args.out)

    if args.png_dir:
        meta = {
            "fps": round(1000.0 / args.delay, 3),
            "frames": len(frames_rgb),
            "dogs": dogs,
            "minutes": args.minutes,
            "png_mode": args.png_mode,
            "scene": "christmas" if christmas else "plain",
        }
        publish_frames(frames_rgb, args.png_dir, meta, args.png_mode == "indexed")
        print("wrote %d PNG frames to %s (%.2f fps)"
              % (len(frames_rgb), args.png_dir, meta["fps"]))
    print("%d frames, %d colors, label=%r, run=%d hold=%d finale=%d, %.1f s"
          % (len(frames_rgb), len(palette), label, n_run, n_hold, n_finale,
             len(frames_rgb) * args.delay / 1000.0))


if __name__ == "__main__":
    main()
