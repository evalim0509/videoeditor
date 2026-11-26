"""Stage: cover / thumbnail image for an edit (always made — user preference).

Picks the best frame of the edit (your face big and clear at an expressive moment, from the
cached face + energy analysis), crops it like the edit, and writes the title on it in the same
font / colour as the edit's intro title (so it matches the references' style). The choice is stored
in the timeline document (`cover`: clip, offset, text, style) so it can be changed in the editor:
"use this frame as the cover", retype the title.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np

from . import db


def choose(doc: dict) -> dict:
    """Default cover: the clip second with the biggest face × energy, title from the intro."""
    from .select import FileAnalysis

    from .visual import detect_faces

    best = None
    for c in doc["clips"]:
        if c.get("mute") and c.get("speed", 1.0) != 1.0:
            continue
        try:
            f = FileAnalysis(c["hash"])
            faces = detect_faces(c["hash"])["samples"]
        except Exception:
            continue
        for smp in faces:
            t = smp["t"]
            if not (c["start"] + 0.2 <= t <= c["end"] - 0.2) or not smp["faces"]:
                continue
            fc = smp["faces"][0]
            # the whole head in the picture (the face box starts at the brows), not at the edge
            if fc["score"] < 0.7 or fc["y"] - 0.45 * fc["h"] < 0.02 or fc["y"] + fc["h"] > 0.92 \
                    or fc["x"] < 0.03 or fc["x"] + fc["w"] > 0.97:
                continue
            area = min(fc["w"] * fc["h"], 0.08)
            centred = 1.0 - abs(fc["x"] + fc["w"] / 2 - 0.5)
            en = float(f.scores["energy"][min(len(f.scores["energy"]) - 1, int(t))])
            score = area * centred * (0.6 + en) * fc["score"]
            if best is None or score > best[0]:
                best = (score, c, t)
    if best is None:
        c = doc["clips"][0]
        best = (0, c, (c["start"] + c["end"]) / 2)
    _, c, t = best
    title = next((it for it in doc.get("texts", []) if it.get("kind") == "title"), None)
    text = title["text"] if title else (doc.get("options") or {}).get("title") or ""
    style = dict(title["style"]) if title else {"font": "serif_italic", "color": "#FFFFFF"}
    return {"clip": c["id"], "offset": round(min(max(0.0, t - c["start"]), c["end"] - c["start"] - 0.05), 3),
            "text": text, "style": style, "auto": True}


def render(doc: dict, out: Path) -> Path | None:
    """Write the cover JPEG for a (normalised) timeline document."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    from .config import ASSETS_DIR
    from .elements import FONTS
    from .media import normalize_video_filters

    cov = doc.get("cover") or choose(doc)
    clip = next((c for c in doc["clips"] if c["id"] == cov.get("clip")), None) or doc["clips"][0]
    t = clip["start"] + min(max(0.0, float(cov.get("offset", 0.0))), clip["end"] - clip["start"] - 0.04)
    W, H = doc["canvas"]["w"], doc["canvas"]["h"]
    m = db.get_media(clip["hash"])
    vf = normalize_video_filters(m["meta"]) + [f"scale={W}:{H}:force_original_aspect_ratio=increase", f"crop={W}:{H}"]
    buf = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{t:.3f}", "-i", m["path"], "-frames:v", "1",
                          "-vf", ",".join(vf), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
    if len(buf) < W * H * 3:
        return None
    im = Image.frombuffer("RGB", (W, H), buf[:W * H * 3]).convert("RGBA")
    text = (cov.get("text") or "").strip()
    if text:
        st = cov.get("style") or {}
        fam = FONTS.get(st.get("font") or "serif_italic", FONTS["serif_italic"])
        size = int(H * 0.13)
        font = ImageFont.truetype(str(ASSETS_DIR / "fonts" / fam[1]), size)
        while font.getlength(text) > 0.88 * W and size > 20:
            size = int(size * 0.9)
            font = ImageFont.truetype(str(ASSETS_DIR / "fonts" / fam[1]), size)
        # soft dark gradient at the bottom so the title reads on any picture
        grad = Image.new("L", (1, H))
        for y in range(H):
            grad.putpixel((0, y), int(170 * max(0.0, (y / H - 0.5) / 0.5) ** 1.5))
        shade = Image.new("RGBA", (W, H), (0, 0, 0, 255))
        shade.putalpha(grad.resize((W, H)))
        im = Image.alpha_composite(im, shade)
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        x, y = W / 2, H * float(cov.get("y", 0.8))
        d.text((x + size * 0.04, y + size * 0.05), text, font=font, fill=(0, 0, 0, 160), anchor="mm")
        layer = layer.filter(ImageFilter.GaussianBlur(size * 0.04))
        d = ImageDraw.Draw(layer)
        col = st.get("color") or "#FFFFFF"
        d.text((x, y), text, font=font, fill=col, anchor="mm", stroke_width=max(1, size // 40),
               stroke_fill=st.get("outline") or "#101010")
        im = Image.alpha_composite(im, layer)
    out = Path(out)
    im.convert("RGB").save(out, quality=90)
    return out
