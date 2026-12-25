#!/usr/bin/env python3
"""Preview rendered frames as the LED panel shows them (needs Pillow).

Usage:
    preview_led.py /config/www/walk_frames preview.gif [--scale 12]

Every panel pixel becomes a round dot on a dark board; the speed comes
from clip.json (written by dachshund_walk_gif.py), else 4 fps.
"""

import argparse
import json
import os

from PIL import Image, ImageDraw

OFF = (22, 22, 26)
BOARD = (12, 12, 14)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("frames_dir")
    ap.add_argument("out", help="animated GIF to write")
    ap.add_argument("--scale", type=int, default=12, help="screen pixels per LED")
    args = ap.parse_args()

    names = sorted(f for f in os.listdir(args.frames_dir)
                   if f.startswith("frame_") and f.endswith(".png"))
    if not names:
        raise SystemExit("no frame_*.png in %s" % args.frames_dir)
    fps = 4.0
    meta = os.path.join(args.frames_dir, "clip.json")
    if os.path.isfile(meta):
        with open(meta, encoding="utf-8") as fh:
            fps = float(json.load(fh).get("fps", fps))

    s, r, pad = args.scale, max(1, args.scale * 5 // 12), 4
    frames = []
    for name in names:
        im = Image.open(os.path.join(args.frames_dir, name)).convert("RGB")
        w, h = im.size
        big = Image.new("RGB", (w * s + 2 * pad, h * s + 2 * pad), BOARD)
        draw = ImageDraw.Draw(big)
        for y in range(h):
            for x in range(w):
                c = im.getpixel((x, y))
                cx, cy = pad + x * s + s // 2, pad + y * s + s // 2
                draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=OFF if c == (0, 0, 0) else c)
        frames.append(big)
    frames[0].save(args.out, save_all=True, append_images=frames[1:],
                   duration=int(1000 / fps), loop=0, optimize=True)
    print("wrote %s: %d frames at %.2f fps" % (args.out, len(frames), fps))


if __name__ == "__main__":
    main()
