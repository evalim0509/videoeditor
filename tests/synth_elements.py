"""Synthetic reference video with vlog text/graphic elements (for detection tests and demos).

Background: short shots cut from real footage. On top (composited frame by frame with PIL so each
animation is exact): an intro title (fade), chapter titles (slide / pop), a camcorder date stamp,
a commentary line (typewriter), a pastel pink bow sticker that pops in a few times, and an outro
card with a fade to black.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONTS = Path(__file__).resolve().parent.parent / "autocut" / "assets" / "fonts"
W, H, FPS, DUR = 1280, 720, 30, 40.0

# (kind, text, font file, rel height, colour, x, y, t0, t1, anim_in)
TEXTS = [
    ("intro", "paris diaries", "PlayfairDisplay-Italic.ttf", 0.11, (255, 255, 255), 0.5, 0.45, 0.4, 3.6, "fade"),
    ("chapter", "day one", "DancingScript.ttf", 0.10, (255, 214, 232), 0.5, 0.5, 9.2, 11.8, "slide"),
    ("commentary", "the view tho", "Caveat.ttf", 0.08, (255, 255, 255), 0.3, 0.28, 15.3, 18.0, "typewriter"),
    ("chapter", "the cafe", "DancingScript.ttf", 0.10, (255, 214, 232), 0.5, 0.5, 21.2, 23.8, "pop"),
    ("outro", "thanks for watching", "PlayfairDisplay-Italic.ttf", 0.085, (255, 255, 255), 0.5, 0.5, 35.4, 40.0, "fade"),
]
STAMP = ("OCT 31 2026", "VT323.ttf", 0.06, (255, 165, 49), 0.86, 0.9)
BOW_AT = [(5.0, 7.0, 0.8, 0.2), (13.0, 15.0, 0.18, 0.72), (26.5, 28.5, 0.8, 0.2), (31.0, 33.0, 0.2, 0.25)]
CUTS = [3.0, 6.0, 9.0, 12.5, 15.0, 18.5, 21.0, 24.5, 27.5, 30.5, 33.5, 36.0]


def make_bow(size: int = 220) -> Image.Image:
    """A pastel pink bow with ribbon tails, drawn procedurally (RGBA)."""
    s = size
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    pink, dark, light = (248, 177, 205, 255), (196, 92, 140, 255), (255, 222, 236, 255)
    # tails
    d.polygon([(s * .47, s * .52), (s * .30, s * .92), (s * .40, s * .88), (s * .45, s * .96), (s * .52, s * .56)], fill=pink, outline=dark)
    d.polygon([(s * .53, s * .52), (s * .70, s * .92), (s * .60, s * .88), (s * .55, s * .96), (s * .48, s * .56)], fill=pink, outline=dark)
    # loops
    d.ellipse([s * .04, s * .18, s * .50, s * .62], fill=pink, outline=dark, width=max(2, s // 40))
    d.ellipse([s * .50, s * .18, s * .96, s * .62], fill=pink, outline=dark, width=max(2, s // 40))
    d.ellipse([s * .14, s * .28, s * .40, s * .50], fill=light)
    d.ellipse([s * .60, s * .28, s * .86, s * .50], fill=light)
    # knot
    d.rounded_rectangle([s * .40, s * .28, s * .60, s * .55], radius=s * .06, fill=(236, 140, 180, 255), outline=dark, width=max(2, s // 40))
    return im


def _text_img(text: str, font: str, rel_h: float, colour, typed: float = 1.0) -> Image.Image:
    f = ImageFont.truetype(str(FONTS / font), int(rel_h * H))
    box = f.getbbox(text)
    pad = 12
    im = Image.new("RGBA", (box[2] - box[0] + 2 * pad, box[3] - box[1] + 2 * pad), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    shown = text[:max(0, int(round(len(text) * typed)))]
    d.text((pad - box[0], pad - box[1]), shown, font=f, fill=colour + (255,), stroke_width=2, stroke_fill=(30, 20, 25, 255))
    return im


def _paste(frame: Image.Image, im: Image.Image, cx: float, cy: float, alpha: float = 1.0, scale: float = 1.0) -> None:
    if scale != 1.0:
        im = im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))), Image.LANCZOS)
    if alpha < 1.0:
        a = im.getchannel("A").point(lambda v: int(v * alpha))
        im = im.copy()
        im.putalpha(a)
    frame.alpha_composite(im, (int(cx * W - im.width / 2), int(cy * H - im.height / 2)))


def make_reference(out: Path, footage: Path, bow_png: Path | None = None) -> dict:
    """Write the synthetic reference; returns the ground truth."""
    dur_src = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                                             "csv=p=0", str(footage)]).decode().strip())
    bounds = [0.0] + CUTS + [DUR]
    rng = np.random.default_rng(3)
    starts = sorted(rng.uniform(1, dur_src - 5, len(bounds) - 1))
    # background: concatenated shots, decoded as raw frames
    inputs, g = [], ""
    for i, (a, b) in enumerate(zip(bounds, bounds[1:])):
        inputs += ["-ss", f"{starts[i]:.2f}", "-t", f"{b - a:.3f}", "-i", str(footage)]
        g += f"[{i}:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,fps={FPS}[v{i}];"
    n = len(bounds) - 1
    g += "".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[bg]"
    dec = subprocess.Popen(["ffmpeg", "-v", "error", *inputs, "-filter_complex", g, "-map", "[bg]", "-f", "rawvideo",
                            "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
    enc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
                            "-r", str(FPS), "-i", "-", "-f", "lavfi", "-t", str(DUR), "-i",
                            "sine=f=220:sample_rate=48000,volume=0.05", "-shortest", "-c:v", "libx264", "-crf", "18",
                            "-pix_fmt", "yuv420p", "-c:a", "aac", str(out)], stdin=subprocess.PIPE)
    bow = Image.open(bow_png).convert("RGBA") if bow_png else make_bow()
    bow = bow.resize((int(0.17 * H), int(0.17 * H)), Image.LANCZOS)
    stamp = _text_img(STAMP[0], STAMP[1], STAMP[2], STAMP[3])
    stamp = stamp.filter(ImageFilter.GaussianBlur(0.4))
    full = {i: _text_img(t[1], t[2], t[3], t[4]) for i, t in enumerate(TEXTS)}
    k = 0
    while True:
        raw = dec.stdout.read(W * H * 3)
        if len(raw) < W * H * 3:
            break
        t = k / FPS
        fr = Image.frombuffer("RGB", (W, H), raw).convert("RGBA")
        _paste(fr, stamp, STAMP[4], STAMP[5])
        for i, (kind, text, font, rh, col, x, y, t0, t1, anim) in enumerate(TEXTS):
            if not (t0 <= t < t1):
                continue
            p = t - t0
            out_a = 1.0 if kind == "outro" else min(1.0, (t1 - t) / 0.3)
            if anim == "fade":
                _paste(fr, full[i], x, y, alpha=min(1.0, p / 0.6) * out_a)
            elif anim == "slide":
                q = min(1.0, p / 0.45)
                _paste(fr, full[i], x - 0.35 * (1 - q) ** 2, y, alpha=out_a)
            elif anim == "pop":
                q = min(1.0, p / 0.3)
                sc = 0.35 + 0.8 * q if q < 1 else 1.0
                _paste(fr, full[i], x, y, scale=min(sc, 1.12) if q < 1 else 1.0, alpha=out_a)
            elif anim == "typewriter":
                q = min(1.0, p / 1.0)
                im = full[i] if q >= 1 else _text_img(text, font, rh, col, typed=q)
                # typewriter keeps the left edge fixed
                left = x - full[i].width / 2 / W
                _paste(fr, im, left + im.width / 2 / W, y, alpha=out_a)
        for t0, t1, x, y in BOW_AT:
            if t0 <= t < t1:
                _paste(fr, bow, x, y)
        if t > DUR - 1.5:  # fade to black
            a = (t - (DUR - 1.5)) / 1.5
            fr = Image.blend(fr, Image.new("RGBA", (W, H), (0, 0, 0, 255)), min(1.0, a))
        enc.stdin.write(fr.convert("RGB").tobytes())
        k += 1
    enc.stdin.close()
    enc.wait()
    dec.wait()
    return {"texts": TEXTS, "stamp": STAMP, "bows": BOW_AT, "cuts": CUTS, "duration": DUR}


if __name__ == "__main__":
    import sys

    out = Path(sys.argv[1])
    make_bow().save(out.with_suffix(".bow.png"))
    print(make_reference(out, Path(sys.argv[2])))
