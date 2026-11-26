"""Stage: vlog text & graphic elements in reference videos.

Finds everything that is *laid on top of* the reference footage — an overlay stays perfectly still
while the video underneath moves — and works out what each one is for:

- intro title     big text in the first seconds
- chapter titles  big centred text in the middle (e.g. "day one", "the café")
- commentary text  smaller remarks placed freely ("the view tho")
- outro           text in the last seconds, plus a fade to black at the end
- date stamp      small text that stays in a corner for most of the video (camcorder look)
- captions        frequent lines in the caption band (only their animation is used here)
- stickers        compact graphics that pop in; these are *lifted* out of the reference (cut out
                  into transparent PNGs, see `lift_sticker`) so the edit can reuse the exact sticker,
                  e.g. an aesthetic bow that no sticker pack has

For each kind it records how it looks: the font class (matched against the bundled fonts),
colour, size, position, how it animates in and out (fade / pop / slide / typewriter / none),
how long it stays and how often it appears.

Cached by file hash (stage "elements_ref"). Lifted stickers go to data/library/stickers/learned/.
"""

from __future__ import annotations

import os
import subprocess
from functools import lru_cache
from pathlib import Path

import numpy as np

from . import db

VERSION = "1"
STAGE = "elements_ref"
DET_FPS = 5.0
WINDOW = 5                  # samples (0.8 s) an overlay must stay perfectly still

# font class → (family name for subtitles, file, italic)
FONTS = {
    "sans": ("Inter SemiBold", "Inter-SemiBold.otf", False),
    "serif": ("Playfair Display", "PlayfairDisplay.ttf", False),
    "serif_italic": ("Playfair Display", "PlayfairDisplay-Italic.ttf", True),
    "script": ("Dancing Script", "DancingScript.ttf", False),
    "formal_script": ("Great Vibes", "GreatVibes.ttf", False),
    "handwritten": ("Caveat", "Caveat.ttf", False),
    "pixel": ("VT323", "VT323.ttf", False),
}
ANIMS = ("none", "fade", "pop", "slide", "typewriter")


# ------------------------------------------------------------------ frames

def _grab(video: Path, times: list[float], W: int, H: int) -> list[np.ndarray]:
    """Frames at the given times (fast seek per frame, a few at once)."""
    from concurrent.futures import ThreadPoolExecutor

    def one(t: float):
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{max(0.0, t):.3f}", "-i", str(video), "-frames:v", "1",
               "-vf", f"scale={W}:{H}:flags=bicubic", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        buf = subprocess.run(cmd, capture_output=True).stdout
        return np.frombuffer(buf[:W * H * 3], np.uint8).reshape(H, W, 3) if len(buf) >= W * H * 3 else None

    with ThreadPoolExecutor(4) as ex:
        return [f for f in ex.map(one, times) if f is not None]


def _grab_span(video: Path, t0: float, t1: float, fps: float, W: int, H: int) -> list[tuple[float, np.ndarray]]:
    from .visual import iter_frames

    out = []
    for t, fr in iter_frames(video, fps, W, H, offset=max(0.0, t0)):
        if t > t1:
            break
        out.append((t, fr))
    return out


# ------------------------------------------------------------------ pass 1: overlay detection

def _boxes(mask: np.ndarray, edges: np.ndarray, w: int, h: int):
    import cv2

    m = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((5, max(5, int(0.02 * w))), np.uint8))
    n, lab, stats, _ = cv2.connectedComponentsWithStats(m, 8)
    for i in range(1, n):
        x, y, bw, bh, area = stats[i]
        if not (0.018 * h <= bh <= 0.35 * h and 0.025 * w <= bw <= 0.95 * w):
            continue
        if x <= 1 or y <= 1 or x + bw >= w - 1 or y + bh >= h - 1:
            continue
        dens = edges[y:y + bh, x:x + bw].mean()
        if dens < 0.06 or area < 0.25 * bw * bh:
            continue
        yield int(x), int(y), int(bw), int(bh), float(dens)


def _overlay_boxes(win: list[np.ndarray], last_rgb: np.ndarray, past: np.ndarray | None = None) -> list[tuple]:
    """New overlays: still, sharp regions laid over the video → (x, y, w, h, kind).

    kind "moving": the video around it moves while it stays put (any overlay: text or sticker).
    kind "popped": the shot is static, but the spot is new since ~1.6 s ago and stays still —
    text that appeared (only trusted for sharp, outlined, text-shaped boxes)."""
    import cv2

    g = np.stack(win).astype(np.int16)
    h, w = g.shape[1:]
    static = (np.abs(g - g[-1]).max(axis=0) < 12)
    changed = np.abs(g[-1] - g[0]) > 20
    changed = cv2.dilate(changed.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    gray = cv2.cvtColor(last_rgb, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(gray, 60, 150) > 0
    near_edge = cv2.dilate(edges.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool)
    out = []
    if changed.mean() >= 0.15:
        for x, y, bw, bh, dens in _boxes(static & near_edge, edges, w, h):
            pad = max(4, int(0.5 * bh))
            x0, y0, x1, y1 = max(0, x - pad), max(0, y - pad), min(w, x + bw + pad), min(h, y + bh + pad)
            ring = changed[y0:y1, x0:x1].copy()
            ring[y - y0:y - y0 + bh, x - x0:x - x0 + bw] = False
            ring_area = (y1 - y0) * (x1 - x0) - bw * bh
            if ring_area > 0 and ring.sum() / ring_area >= 0.6:
                out.append((x, y, bw, bh, "moving"))
    if past is not None:
        new = cv2.dilate((np.abs(g[-1] - past.astype(np.int16)) > 25).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
        for x, y, bw, bh, dens in _boxes(static & near_edge & new, edges, w, h):
            if bw < 2.2 * bh or bh > 0.2 * h or dens < 0.12:
                continue
            sub = gray[y:y + bh, x:x + bw]
            if float(np.percentile(sub, 95)) - float(np.percentile(sub, 5)) < 120:
                continue
            if not any(_iou((x, y, bw, bh), o[:4]) > 0.3 for o in out):
                out.append((x, y, bw, bh, "popped"))
    return out


class _Tracker:
    """Links detections over time. An overlay found once is followed by comparing its spot with
    how it looked (works in static shots too, where nothing new is detected)."""

    def __init__(self):
        self.events: list[dict] = []

    def step(self, t: float, gray: np.ndarray, dets: list[tuple], past: np.ndarray | None = None) -> None:
        live = [e for e in self.events if t - e["t1"] <= 0.61]
        for e in live:
            # following by looks: text-shaped overlays only, and not too long after it was last
            # detected for real (a static background would otherwise "match" forever)
            if not e["text"] or t - e["t_det"] > 4.0:
                continue
            x, y, w, h = e["tbox"]
            cur = gray[y:y + h, x:x + w].astype(np.int16)
            d = np.abs(cur - e["tmpl"])[e["strong"]]
            # most of its sharp detail still exactly where it was (the box may include some video),
            # and it looks more like the overlay than like the spot before the overlay appeared
            if len(d) and float(np.mean(d < 20)) >= 0.5 and (
                    e["pre"] is None or d.mean() < 0.7 * np.abs(cur - e["pre"])[e["strong"]].mean()):
                e["t1"] = t
        for det in dets:
            box = tuple(det[:4])
            best = max(live, key=lambda e: _iou(e["boxes"][-1], box), default=None)
            if best is not None and _iou(best["boxes"][-1], box) >= 0.4:
                best["boxes"].append(box)
                best["t1"] = best["t_det"] = t
                best["n"] += 1
                continue
            x, y, w, h = box
            tmpl = gray[y:y + h, x:x + w].astype(np.int16)
            strong = np.abs(tmpl - np.median(tmpl)) > 30
            if strong.sum() < 10:
                strong = np.ones_like(strong)
            e = {"t0": t, "t1": t, "t_det": t, "n": 1, "boxes": [box], "tbox": box, "tmpl": tmpl, "strong": strong,
                 "text": w >= 2.0 * h, "pre": None if past is None else past[y:y + h, x:x + w].astype(np.int16)}
            self.events.append(e)
            live.append(e)

    def result(self) -> list[dict]:
        out = []
        for e in self.events:
            if e["n"] < 2 or e["t1"] - e["t0"] < 0.55:
                continue
            b = np.median(np.array(e["boxes"]), axis=0)
            out.append({"t0": round(e["t0"] - (WINDOW - 1) / DET_FPS, 2), "t1": round(e["t1"], 2),
                        "box": [int(v) for v in b]})
        return out


def _iou(a, b) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    return inter / (aw * ah + bw * bh - inter + 1e-9)


# ------------------------------------------------------------------ fonts

def _tiles(mask: np.ndarray) -> np.ndarray:
    """Glyph-shape descriptors: the text line scaled to 32 px high, cut into overlapping square
    tiles, HOG per tile (stroke angles, thickness changes, serifs, loops)."""
    import cv2

    ys, xs = np.nonzero(mask)
    if len(ys) < 30:
        return np.zeros((0, 324), np.float32)
    m = mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1].astype(np.uint8) * 255
    h, w = m.shape
    m = cv2.GaussianBlur(cv2.resize(m, (max(32, int(w * 32 / h)), 32), interpolation=cv2.INTER_AREA), (3, 3), 0.7)
    hog = cv2.HOGDescriptor((32, 32), (16, 16), (8, 8), (8, 8), 9)
    out = [hog.compute(m[:, x:x + 32]).ravel() for x in range(0, m.shape[1] - 31, 12) if m[:, x:x + 32].mean() > 8]
    if not out:
        return np.zeros((0, 324), np.float32)
    T = np.array(out, np.float32)
    return T / (np.linalg.norm(T, axis=1, keepdims=True) + 1e-6)


_SAMPLES = ["paris diaries", "day one", "the view tho", "thanks for watching", "OCT 31 2026", "summer vlog",
            "coffee date", "Weekend in Tokyo", "so good", "GOLDEN HOUR", "my morning routine", "Day 3 - Kyoto"]


@lru_cache(maxsize=1)
def _font_model() -> tuple[np.ndarray, np.ndarray]:
    """k-NN font classifier over glyph tiles of the bundled fonts, rendered both clean and the way
    text looks in a video (outlined, on a busy background, slightly soft) and measured through
    the same mask extraction as real overlays."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    from .config import ASSETS_DIR

    rng = np.random.default_rng(7)
    X, y = [], []
    for cls, (_, file, _) in FONTS.items():
        for txt in _SAMPLES:
            for px in (18, 28, 40):
                f = ImageFont.truetype(str(ASSETS_DIR / "fonts" / file), px)
                b = f.getbbox(txt)
                tw, th = b[2] - b[0] + 16, b[3] - b[1] + 16
                im = Image.new("L", (tw, th), 0)
                ImageDraw.Draw(im).text((8 - b[0], 8 - b[1]), txt, font=f, fill=255)
                noise = rng.integers(0, 255, (max(2, th // 6), max(2, tw // 6), 3), dtype=np.uint8)
                bg = Image.fromarray(noise).resize((tw, th), Image.BICUBIC)
                fill = tuple(int(v) for v in rng.integers(180, 256, 3))
                ImageDraw.Draw(bg).text((8 - b[0], 8 - b[1]), txt, font=f, fill=fill,
                                        stroke_width=max(1, px // 18), stroke_fill=(25, 20, 20))
                arr = np.array(bg.filter(ImageFilter.GaussianBlur(0.5)))
                for mask in (np.array(im) > 127, _appearance([arr, arr, arr], (0, 0, tw, th), classify=False)["mask"]):
                    T = _tiles(mask)
                    X.append(T)
                    y += [cls] * len(T)
    return np.concatenate(X), np.array(y)


def classify_font(mask: np.ndarray) -> str:
    T = _tiles(mask)
    if not len(T):
        return "sans"
    X, y = _font_model()
    votes: dict[str, int] = {}
    for row in T @ X.T:
        for i in np.argpartition(-row, 5)[:5]:
            votes[y[i]] = votes.get(y[i], 0) + 1
    return max(votes, key=votes.get)


# ------------------------------------------------------------------ pass 2: describe one overlay

def _appearance(frames: list[np.ndarray], box, classify: bool = True) -> dict:
    """Median look of an overlay → text mask, fill colour, font class, contrast.

    Overlay text has a uniform fill colour that stands out sharply from what's right around it
    (an outline, shadow or the video). So: try the main colours of the box's still pixels and keep
    the one with the strongest contrast against its own 2-pixel surroundings. Background clutter
    never gets a high contrast this way, which also makes `contrast` a good "is this text?" test."""
    import cv2

    x, y, w, h = box
    stack = np.stack([f[y:y + h, x:x + w] for f in frames]).astype(np.int16)
    med = np.median(stack, axis=0).astype(np.uint8)
    std = stack.mean(axis=3).std(axis=0)
    low = std < max(5.0, float(np.percentile(std, 30)))
    lum = med.astype(np.float32) @ np.array([0.299, 0.587, 0.114], np.float32)
    px = med.reshape(-1, 3)[low.ravel()].astype(np.int32)
    empty = {"mask": low, "full_mask": low, "color": "#FFFFFF", "font": "sans", "med": med, "contrast": 0.0}
    if len(px) < 20:
        return empty
    q = px // 24
    keys, counts = np.unique(q[:, 0] * 10000 + q[:, 1] * 100 + q[:, 2], return_counts=True)
    cands = []
    for k in keys[np.argsort(-counts)[:8]]:
        c = np.array([k // 10000, (k // 100) % 100, k % 100]) * 24 + 12
        mask = low & (np.abs(med.astype(np.int32) - c).max(axis=2) <= 36)
        if mask.mean() < 0.03:
            continue
        ring = cv2.dilate(mask.astype(np.uint8), np.ones((5, 5), np.uint8)).astype(bool) & ~mask
        if not ring.any():
            continue
        con = abs(float(np.median(lum[mask])) - float(np.median(lum[ring])))
        # the fill is wrapped in one uniform outline/shadow; an outline's surroundings are mixed
        score = con * np.sqrt(mask.mean()) / (1 + float(lum[ring].std()) / 40)
        hsv_s = float(c.max() - c.min())
        cands.append((score, con, mask, float(c @ np.array([0.299, 0.587, 0.114])) + 0.5 * hsv_s))
    if not cands:
        return empty
    # fill vs outline: both contrast strongly with each other; the fill is the lighter/colourful one
    top = max(c[0] for c in cands)
    _, con, mask, _ = max((c for c in cands if c[0] >= 0.6 * top), key=lambda c: c[3])
    col = np.median(med[mask], axis=0)
    return {"mask": mask, "full_mask": low, "color": "#{:02X}{:02X}{:02X}".format(*[int(c) for c in col]),
            "font": classify_font(mask) if classify else "sans", "med": med, "contrast": round(con, 1)}


def _anim_in(video: Path, crop, ev: dict, tmpl: dict, W: int, H: int) -> str:
    """How the overlay arrives: compare frames just before it settles with its final look."""
    import cv2

    cw, ch, cx, cy = crop
    x, y, w, h = ev["box"]
    t_settle = ev["t0"]
    frames = _grab_span(video, max(0.0, t_settle - 1.3), t_settle + 0.9, 15.0, W, H)
    if len(frames) < 6:
        return "none"
    T = cv2.cvtColor(tmpl["med"], cv2.COLOR_RGB2GRAY).astype(np.float32)
    mask = tmpl.get("full_mask", tmpl["mask"])
    gT = np.hypot(cv2.Sobel(T, cv2.CV_32F, 1, 0), cv2.Sobel(T, cv2.CV_32F, 0, 1))
    em = cv2.dilate(mask.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    if gT[em].mean() < 1e-3:
        return "none"
    padx, pady = int(0.6 * w) + 2, int(0.6 * h) + 2
    rows = []
    for t, fr in frames:
        fr = fr[cy:cy + ch, cx:cx + cw]
        G = cv2.cvtColor(fr, cv2.COLOR_RGB2GRAY).astype(np.float32)
        gF = np.hypot(cv2.Sobel(G, cv2.CV_32F, 1, 0), cv2.Sobel(G, cv2.CV_32F, 0, 1))
        box_g = gF[y:y + h, x:x + w]
        strength = float(box_g[em].mean() / gT[em].mean())
        half = w // 2
        left = float(box_g[:, :half][em[:, :half]].mean() / (gT[:, :half][em[:, :half]].mean() + 1e-6)) if em[:, :half].any() else 0
        right = float(box_g[:, half:][em[:, half:]].mean() / (gT[:, half:][em[:, half:]].mean() + 1e-6)) if em[:, half:].any() else 0
        same = float(np.corrcoef(box_g[em], gT[em])[0, 1]) if em.sum() > 5 else 0.0
        # best match anywhere nearby, at a few scales (pop = smaller/bigger, slide = shifted)
        x0, y0 = max(0, x - padx), max(0, y - pady)
        region = gF[y0:min(gF.shape[0], y + h + pady), x0:min(gF.shape[1], x + w + padx)]
        best = (-1.0, 0, 0, 1.0)
        for s in (0.5, 0.7, 0.85, 1.0):
            tw, th = max(4, int(w * s)), max(4, int(h * s))
            if tw >= region.shape[1] or th >= region.shape[0]:
                continue
            tt = cv2.resize(gT, (tw, th))
            if tt.std() < 1e-3:
                continue
            r = cv2.matchTemplate(region, tt, cv2.TM_CCOEFF_NORMED)
            _, mv, _, ml = cv2.minMaxLoc(r)
            cxm, cym = x0 + ml[0] + tw / 2, y0 + ml[1] + th / 2
            if mv > best[0]:
                best = (float(mv), cxm - (x + w / 2), cym - (y + h / 2), s)
        rows.append({"t": t, "strength": strength, "left": left, "right": right, "same": same, "best": best})
    # settled = from the end backwards while it looks like the final overlay
    k_full = len(rows) - 1
    while k_full > 0 and rows[k_full - 1]["same"] > 0.8 and rows[k_full - 1]["strength"] > 0.85:
        k_full -= 1
    k_gone = k_full
    while k_gone > 0 and not (rows[k_gone]["best"][0] < 0.35 and rows[k_gone]["strength"] < 0.35):
        k_gone -= 1
    mid = rows[k_gone + 1:k_full]
    if len(mid) < 2:
        return "none"
    votes = {"slide": 0, "pop": 0, "typewriter": 0, "fade": 0}
    for r in mid:
        sc, dx, dy, s = r["best"]
        if sc >= 0.4 and (abs(dx) > 0.08 * w or abs(dy) > 0.25 * h) and s >= 0.85:
            votes["slide"] += 1
        elif sc >= 0.4 and s < 0.9 and abs(dx) < 0.15 * w:
            votes["pop"] += 1
        elif r["left"] > 0.6 and r["right"] < 0.45:
            votes["typewriter"] += 1
        elif r["same"] > 0.45 and 0.1 < r["strength"] < 0.9:
            votes["fade"] += 1
    kind, n = max(votes.items(), key=lambda kv: kv[1])
    return kind if n >= max(1, len(mid) // 3) else "none"


def _anim_out(video: Path, crop, ev: dict, tmpl: dict, W: int, H: int) -> str:
    import cv2

    cw, ch, cx, cy = crop
    x, y, w, h = ev["box"]
    frames = _grab_span(video, ev["t1"], ev["t1"] + 1.0, 15.0, W, H)
    T = cv2.cvtColor(tmpl["med"], cv2.COLOR_RGB2GRAY).astype(np.float32)
    em = tmpl.get("full_mask", tmpl["mask"])
    gT = np.hypot(cv2.Sobel(T, cv2.CV_32F, 1, 0), cv2.Sobel(T, cv2.CV_32F, 0, 1))
    if not em.any() or gT[em].mean() < 1e-3:
        return "none"
    s = []
    for _, fr in frames:
        G = cv2.cvtColor(fr[cy:cy + ch, cx:cx + cw], cv2.COLOR_RGB2GRAY).astype(np.float32)
        gF = np.hypot(cv2.Sobel(G, cv2.CV_32F, 1, 0), cv2.Sobel(G, cv2.CV_32F, 0, 1))[y:y + h, x:x + w]
        s.append(float(gF[em].mean() / gT[em].mean()))
    partial = sum(1 for v in s if 0.2 < v < 0.8)
    return "fade" if partial >= 2 else "none"


# ------------------------------------------------------------------ sticker lifting

def lift_sticker(file_hash: str, ev: dict, crop, W: int, H: int, out: Path) -> dict | None:
    """Cut a sticker out of the reference into a transparent PNG.

    While a sticker is on screen it doesn't change, but the video under it does: pixels that stay
    the same across the appearance (and differ from the moment before it popped in) are the
    sticker. Uses the original file (sharper than the proxy)."""
    import cv2
    from PIL import Image
    from scipy.ndimage import binary_fill_holes

    media = db.get_media(file_hash)
    src = Path(media["path"]) if media.get("path") and Path(media["path"]).exists() else Path(media["proxy_path"])
    k = 2 if src != Path(media["proxy_path"]) else 1
    cw, ch, cx, cy = crop
    x, y, w, h = ev["box"]
    padx, pady = int(0.3 * w) + 3, int(0.3 * h) + 3
    X0, Y0 = max(0, x - padx), max(0, y - pady)
    X1, Y1 = min(cw, x + w + padx), min(ch, y + h + pady)
    times = list(np.linspace(ev["t0"] + 0.1, ev["t1"], 8))
    frames = _grab(src, times + [ev["t0"] - 1.2], W * k, H * k)
    if len(frames) < 6:
        return None
    sl = (slice((cy + Y0) * k, (cy + Y1) * k), slice((cx + X0) * k, (cx + X1) * k))
    stack = np.stack([f[sl] for f in frames[:-1]]).astype(np.float32)
    before = frames[-1][sl].astype(np.float32)
    med = np.median(stack, axis=0)
    std = stack.std(axis=0).max(axis=2)
    diff_before = np.abs(med - before).max(axis=2)
    still = std < 10
    ring = np.ones_like(still)
    iy0, ix0 = (y - Y0) * k, (x - X0) * k
    ring[iy0:iy0 + h * k, ix0:ix0 + w * k] = False
    if still[ring].mean() > 0.6 and (diff_before[ring] > 30).mean() < 0.3:
        return None   # nothing moved around it: can't separate the sticker from the background
    alpha = still & ((diff_before > 25) | (still[ring].mean() < 0.4))
    alpha = cv2.morphologyEx(alpha.astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, lab, stats, cent = cv2.connectedComponentsWithStats(alpha, 8)
    if n < 2:
        return None
    # keep components overlapping the detected box, biggest first
    keep = np.zeros_like(alpha, bool)
    for i in range(1, n):
        bx, by, bw, bh, area = stats[i]
        if area >= 0.02 * w * h * k * k and not (bx + bw < ix0 or bx > ix0 + w * k or by + bh < iy0 or by > iy0 + h * k):
            keep |= lab == i
    if keep.sum() < 0.15 * w * h * k * k:
        return None
    # it popped in: most of it looked different just before (scenery that held still didn't)
    if float(np.mean(diff_before[keep] > 25)) < 0.5:
        return None
    # a sticker is one solid shape (scenery cut-outs are ragged)
    cnts, _ = cv2.findContours(keep.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    hull = sum(cv2.contourArea(cv2.convexHull(c)) for c in cnts)
    if len(cnts) > 3 or hull <= 0 or keep.sum() / hull < 0.7:
        return None
    keep = binary_fill_holes(cv2.morphologyEx(keep.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8)) > 0)
    a = cv2.GaussianBlur(keep.astype(np.float32), (3, 3), 0.8)
    ys, xs = np.nonzero(keep)
    y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
    rgba = np.dstack([med, a[..., None] * 255]).clip(0, 255).astype(np.uint8)[y0:y1, x0:x1]
    out.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgba, "RGBA").save(out)
    return {"file": out.name, "w": int(x1 - x0), "h": int(y1 - y0)}


def _signature(png: Path) -> np.ndarray:
    from PIL import Image

    im = Image.open(png).convert("RGBA").resize((16, 16))
    a = np.asarray(im).astype(np.float32)
    return np.concatenate([(a[..., :3] * a[..., 3:] / 255).ravel(), a[..., 3].ravel()])


# ------------------------------------------------------------------ per reference

def measure_elements(file_hash: str, *, force: bool = False) -> dict:
    if not force:
        cached = db.cache_get(file_hash, STAGE, VERSION)
        if cached is not None:
            return cached
    import cv2

    from .library import user_dir
    from .style import detect_crop
    from .visual import _proxy_dims, iter_frames

    media = db.get_media(file_hash)
    proxy = Path(media["proxy_path"])
    dur = float(media["meta"]["duration"])
    W, H = _proxy_dims(media)
    crop = detect_crop(proxy, dur, W, H) or (W, H, 0, 0)
    cw, ch, cx, cy = crop
    src = Path(media["path"]) if media.get("path") and Path(media["path"]).exists() else proxy
    k = 2 if src != proxy and min(int(media["meta"].get("display_height", 0)), int(media["meta"].get("display_width", 0))) >= 1.4 * min(W, H) else 1
    tracker, luma, hist = _Tracker(), [], []
    for t, fr in iter_frames(proxy, DET_FPS, W, H, offset=0.0):
        fr = fr[cy:cy + ch, cx:cx + cw]
        g = cv2.cvtColor(fr, cv2.COLOR_RGB2GRAY)
        luma.append((round(t, 2), float(g.mean()) / 255))
        hist = (hist + [g])[-(WINDOW + 4):]
        if len(hist) >= WINDOW:
            past = hist[0] if len(hist) == WINDOW + 4 else None
            tracker.step(t, g, _overlay_boxes(hist[-WINDOW:], fr, past), past)
    events = tracker.result()
    # describe every overlay
    texts, graphics = [], []
    for ev in events:
        x, y, w, h = ev["box"]
        item = {"t0": ev["t0"], "t1": ev["t1"], "x": round((x + w / 2) / cw, 3), "y": round((y + h / 2) / ch, 3),
                "w": round(w / cw, 3), "h": round(h / ch, 3), "box": ev["box"]}
        if w < 2.0 * h:
            graphics.append(item)
            continue
        if w < 0.05 * cw or h < 0.025 * ch:
            continue
        # look at it once it has settled (not while it is still fading/typing in); colour and font
        # from the sharper original, animation from the proxy
        ta = ev["t0"] + min(0.8, 0.5 * (ev["t1"] - ev["t0"]))
        times = list(np.linspace(ta, min(ev["t1"], ta + 2.0), 5))
        hi = _grab(src, times, W * k, H * k)
        if len(hi) < 3:
            continue
        fine = _appearance([f[cy * k:(cy + ch) * k, cx * k:(cx + cw) * k] for f in hi], [v * k for v in ev["box"]])
        look = fine if k == 1 else _appearance(
            [cv2.resize(f, (W, H), interpolation=cv2.INTER_AREA)[cy:cy + ch, cx:cx + cw] for f in hi], ev["box"], classify=False)
        ncomp = cv2.connectedComponents(fine["mask"].astype(np.uint8), 8)[0] - 1
        if os.environ.get("AUTOCUT_DEBUG_ELEMENTS"):
            print("ev", ev["t0"], ev["t1"], ev["box"], "ncomp", ncomp, "con", fine["contrast"], fine["color"])
        if ncomp < 2 or fine["contrast"] < 85:
            continue
        item.update(color=fine["color"], font=str(fine["font"]), contrast=fine["contrast"],
                    anim_in=_anim_in(proxy, crop, ev, look, W, H),
                    anim_out=_anim_out(proxy, crop, ev, look, W, H) if ev["t1"] < dur - 0.5 else "none")
        texts.append(item)
    texts = _dedupe(texts)
    roles = classify_roles(texts, dur)
    # lift stickers (pop-in graphics, not logos that sit there all the time)
    lifted = []
    learned_dir = user_dir("stickers") / "learned"
    for old in learned_dir.glob(f"{file_hash[:10]}_*.png"):
        old.unlink()
    for i, gph in enumerate(graphics):
        span = gph["t1"] - gph["t0"]
        if span > 10 or span > 0.6 * dur or gph["t0"] < 0.3 or max(gph["w"], gph["h"]) < 0.06:
            continue
        res = lift_sticker(file_hash, gph, crop, W, H, learned_dir / f"{file_hash[:10]}_{i}.png")
        if res:
            lifted.append({**{k: gph[k] for k in ("t0", "t1", "x", "y", "w", "h")}, "file": res["file"]})
    # the same sticker used several times → one file, several uses
    uniq: list[dict] = []
    for s in lifted:
        sig = _signature(learned_dir / s["file"])
        for u in uniq:
            if np.abs(u["sig"] - sig).mean() < 22:
                u["uses"].append(s)
                (learned_dir / s["file"]).unlink(missing_ok=True)
                break
        else:
            uniq.append({"sig": sig, "file": s["file"], "uses": [s]})
    stickers = [{"asset": f"learned:{u['file']}", "uses": [{k: s[k] for k in ("t0", "t1", "x", "y", "w", "h")} for s in u["uses"]]}
                for u in uniq]
    # fade from/to black
    lv = np.array([v for _, v in luma]) if luma else np.zeros(1)
    n2 = int(2 * DET_FPS)
    fade_out = bool(len(lv) > 4 * n2 and lv[-1] < 0.06 and np.median(lv[-3 * n2:-n2]) > 0.18 and lv[-n2 // 2] > lv[-1] + 0.02)
    fade_in = bool(len(lv) > 4 * n2 and lv[0] < 0.06 and np.median(lv[n2:2 * n2]) > 0.18)
    result = {"duration": dur, "crop": list(crop), "texts": [{k: v for k, v in t.items() if k != "box"} for t in texts],
              "graphics": [{k: v for k, v in g.items() if k != "box"} for g in graphics],
              "roles": roles, "stickers": stickers, "fade_in": fade_in, "fade_out": fade_out}
    db.cache_put(file_hash, STAGE, VERSION, result)
    return result


def _dedupe(texts: list[dict]) -> list[dict]:
    """One overlay found twice (overlapping boxes at the same time) → keep the clearer one."""
    keep: list[dict] = []
    for t in sorted(texts, key=lambda t: -t.get("contrast", 0)):
        same = any(min(t["t1"], k["t1"]) - max(t["t0"], k["t0"]) > 0.3 and _iou(t["box"], k["box"]) > 0.3 for k in keep)
        if not same:
            keep.append(t)
    return sorted(keep, key=lambda t: t["t0"])


def classify_roles(texts: list[dict], dur: float) -> dict[str, list[int]]:
    """Which text overlay is an intro, chapter title, commentary, outro, date stamp or caption."""
    roles: dict[str, list[int]] = {k: [] for k in ("stamp", "caption", "intro", "outro", "chapter", "commentary")}
    used: set[int] = set()
    # date stamp: the same small box in a corner for a good part of the video
    def same_spot(r: dict, t: dict) -> bool:
        # overlapping boxes (a stamp is sometimes found whole, sometimes in parts)
        ix = min(r["x"] + r["w"] / 2, t["x"] + t["w"] / 2) - max(r["x"] - r["w"] / 2, t["x"] - t["w"] / 2)
        iy = min(r["y"] + r["h"] / 2, t["y"] + t["h"] / 2) - max(r["y"] - r["h"] / 2, t["y"] - t["h"] / 2)
        return ix > 0 and iy > 0 and ix * iy >= 0.5 * min(r["w"] * r["h"], t["w"] * t["h"]) and abs(r["h"] - t["h"]) < 0.03

    groups: list[list[int]] = []
    for i, t in enumerate(texts):
        g = next((g for g in groups if any(same_spot(texts[j], t) for j in g)), None)
        if g is None:
            groups.append([i])
        else:
            g.append(i)
    for g in groups:
        r = texts[g[0]]
        cover = sum(texts[i]["t1"] - texts[i]["t0"] + 0.8 for i in g)
        corner = (r["x"] < 0.33 or r["x"] > 0.67) and (r["y"] < 0.22 or r["y"] > 0.78)
        if corner and r["h"] <= 0.1 and cover >= 0.35 * dur:
            roles["stamp"] += g
            used.update(g)
    # captions: frequent short lines in the caption band
    band = [i for i, t in enumerate(texts) if i not in used and (t["y"] > 0.75 or t["y"] < 0.15)
            and t["h"] <= 0.07 and t["t1"] - t["t0"] <= 8]
    if band:   # the busiest band (same height ± 4 %), with a centred line in it
        ys = np.array([texts[i]["y"] for i in band])
        yc = max(ys, key=lambda y: int(np.sum(np.abs(ys - y) < 0.04)))
        band = [i for i in band if abs(texts[i]["y"] - yc) < 0.04]
        if not any(abs(texts[i]["x"] - 0.5) < 0.15 for i in band):
            band = []
    if len(band) >= max(3, 1.5 * dur / 60):
        roles["caption"] = band
        used.update(band)
    intro_end = max(6.0, 0.08 * dur)
    for i, t in enumerate(texts):
        if i in used:
            continue
        big = t["h"] >= 0.06
        centred = abs(t["x"] - 0.5) < 0.12
        if t["t0"] < intro_end and abs(t["x"] - 0.5) < 0.25 and (big or centred):
            roles["intro"].append(i)
        elif t["t0"] > dur - 12 and (big or centred):
            roles["outro"].append(i)
        elif centred and (big or abs(t["y"] - 0.5) < 0.2):   # incl. small centred labels ("airbnb tour!")
            roles["chapter"].append(i)
        else:
            roles["commentary"].append(i)
    # a small line next to a title at the same time is part of that title ("paris" + "preview")
    titles = [texts[j] for r in ("intro", "chapter", "outro") for j in roles[r]]

    def part_of_title(t: dict) -> bool:
        near = [u for u in titles if abs(t["y"] - u["y"]) < 0.2 and abs(t["x"] - u["x"]) < 0.2]
        overlap = sum(max(0.0, min(t["t1"], u["t1"]) - max(t["t0"], u["t0"])) for u in near)
        return overlap > 0.4 * (t["t1"] - t["t0"])

    # on screen from the very first frame and gone soon: player UI of a screen recording
    roles["commentary"] = [i for i in roles["commentary"] if not part_of_title(texts[i]) and texts[i]["t0"] > 0.1]
    return roles


# ------------------------------------------------------------------ across references

def _style_of(items: list[dict], role: str = "") -> dict:
    from collections import Counter

    def common(key, default):
        c = Counter(it.get(key) for it in items if it.get(key))
        return c.most_common(1)[0][0] if c else default

    return {"font": common("font", "sans"), "color": common("color", "#FFFFFF"),
            # box height → font size: mixed-case text spans ~ the font size, a stamp is digits/capitals
            "size": round(float(np.median([it["h"] for it in items])) * (1.35 if role == "stamp" else 0.95), 4),
            "x": round(float(np.median([it["x"] for it in items])), 3),
            "y": round(float(np.median([it["y"] for it in items])), 3),
            "anim_in": common("anim_in", "none"), "anim_out": common("anim_out", "none"),
            "seconds": round(float(np.median([it["t1"] - it["t0"] + 0.8 for it in items])), 2)}


def summarize(refs: list[dict]) -> dict:
    """Aggregate per-reference elements for the StyleProfile."""
    if not refs:
        return {}
    minutes = max(1e-6, sum(r["duration"] for r in refs) / 60)
    out: dict = {"references": len(refs)}
    # roles are worked out here (not cached) so better rules apply to old measurements too
    roles = [classify_roles(r["texts"], r["duration"]) for r in refs]
    for role in ("intro", "outro", "stamp", "chapter", "commentary", "caption"):
        items = [r["texts"][i] for r, ro in zip(refs, roles) for i in ro.get(role, [])]
        share = sum(1 for ro in roles if ro.get(role)) / len(refs)
        if not items:
            out[role] = {"share": 0.0, "per_minute": 0.0}
            continue
        count = len(items)
        if role == "chapter":   # the same title shown again over a few shots is one chapter
            count = 0
            for r, ro in zip(refs, roles):
                last = -99.0
                for t0 in sorted(r["texts"][i]["t0"] for i in ro.get(role, [])):
                    count += t0 - last > 10.0
                    last = t0
        out[role] = {"share": round(share, 2), "per_minute": round(count / minutes, 2), **_style_of(items, role)}
    out["fade_out"] = round(sum(1 for r in refs if r.get("fade_out")) / len(refs), 2)
    out["fade_in"] = round(sum(1 for r in refs if r.get("fade_in")) / len(refs), 2)
    st = []
    for r in refs:
        for s in r.get("stickers", []):
            u = s["uses"]
            st.append({"asset": s["asset"], "uses": len(u), "x": round(float(np.median([v["x"] for v in u])), 3),
                       "y": round(float(np.median([v["y"] for v in u])), 3),
                       "size": round(float(np.median([max(v["w"], v["h"]) for v in u])), 3),
                       "places": [[v["x"], v["y"], round(max(v["w"], v["h"]), 3)] for v in u],
                       "seconds": round(float(np.median([v["t1"] - v["t0"] + 0.8 for v in u])), 2)})
    out["stickers"] = sorted(st, key=lambda s: -s["uses"])
    out["stickers_per_minute"] = round(sum(s["uses"] for s in st) / minutes, 2)
    return out


def enabled(summary: dict | None) -> dict:
    """Which elements the references actually use."""
    s = summary or {}
    g = lambda role, key: (s.get(role) or {}).get(key, 0)  # noqa: E731
    return {"intro": g("intro", "share") >= 0.5, "outro": g("outro", "share") >= 0.5 or s.get("fade_out", 0) >= 0.5,
            "outro_text": g("outro", "share") >= 0.5, "fade_out": s.get("fade_out", 0) >= 0.5,
            "stamp": g("stamp", "share") >= 0.5, "chapters": g("chapter", "per_minute") >= 0.5,
            "commentary": g("commentary", "per_minute") >= 1.0,
            "learned_stickers": bool(s.get("stickers")) and s.get("stickers_per_minute", 0) >= 1.0}


def explain(s: dict) -> list[str]:
    if not s:
        return []
    on = enabled(s)
    names = {"sans": "a clean sans-serif", "serif": "a serif", "serif_italic": "an elegant italic serif",
             "script": "a flowing script", "formal_script": "a formal script", "handwritten": "a handwritten",
             "pixel": "a pixel/camcorder"}
    anim = {"fade": "fades in", "pop": "pops in", "slide": "slides in", "typewriter": "types on", "none": "cuts in"}
    out = []
    for role, label in (("intro", "an intro title"), ("chapters", "chapter titles"), ("commentary", "commentary text"),
                        ("outro_text", "an outro card"), ("stamp", "a date stamp")):
        if on[role]:
            st = s[{"chapters": "chapter", "outro_text": "outro"}.get(role, role)]
            out.append(f"Uses {label} in {names.get(st['font'], st['font'])} font that {anim.get(st['anim_in'], 'appears')}.")
    if on["fade_out"]:
        out.append("Ends with a fade to black.")
    if on["learned_stickers"]:
        out.append(f"Has its own stickers ({len(s['stickers'])} lifted from the video and reused in your edit).")
    return out
