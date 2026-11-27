"""Stage: the picture *look* of the reference videos (stage "look_ref", CLI `autocut look <refs>`)
and the FFmpeg filters that recreate it.

Per reference (sampled frames inside the real picture):
- cinematic bars  black bands top and bottom inside the frame (or a picture wider than 2:1)
- border / frame  an even, single-colour margin on all four sides (e.g. a white photo border)
- grain           fine flicker between consecutive frames in flat, still areas (film grain changes
                  every frame; compression noise and clean phone video mostly don't)
- vignette        corners clearly darker than the middle in most shots
(a soft glow and light leaks can't be measured reliably — the leak measure is recorded but not trusted — so
they are only applied when you switch them on)

Applied to edits as `doc["look"]` = {bars, border, grain, vignette, glow, leaks} (editable).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from . import db

VERSION = "1"
STAGE = "look_ref"


def measure_look(file_hash: str, *, force: bool = False) -> dict:
    if not force:
        cached = db.cache_get(file_hash, STAGE, VERSION)
        if cached is not None:
            return cached
    import cv2

    from .style import detect_crop
    from .visual import _proxy_dims, iter_frames

    media = db.get_media(file_hash)
    proxy = Path(media["proxy_path"])
    dur = float(media["meta"]["duration"])
    W, H = _proxy_dims(media)
    crop = detect_crop(proxy, dur, W, H) or (W, H, 0, 0)
    cw, ch, cx, cy = crop
    fps = min(2.0, 80.0 / max(1.0, dur))
    bars, borders, vig, glow, leaks, grain = [], [], [], [], [], []
    framed = (cw, ch) != (W, H)
    band_cols: list[np.ndarray] = []
    prev = None
    warm_hist = []
    for t, f in iter_frames(proxy, fps, W, H, offset=0.3):
        if framed:   # what surrounds the real picture: black bars or a coloured border?
            outside = np.ones((H, W), bool)
            outside[cy:cy + ch, cx:cx + cw] = False
            px = f[outside].astype(np.float32)
            if px.std(axis=0).max() < 8:
                band_cols.append(px.mean(axis=0))
        f = f[cy:cy + ch, cx:cx + cw]
        g = cv2.cvtColor(f, cv2.COLOR_RGB2GRAY).astype(np.float32)
        h, w = g.shape
        if g.mean() < 15:      # black frame (fade): nothing to learn
            prev = None
            continue
        # bars: top and bottom bands black and flat
        band = int(0.06 * h)
        top, bot = g[:band], g[-band:]
        bars.append(bool(top.mean() < 10 and bot.mean() < 10 and top.std() < 4 and bot.std() < 4 and g[band:-band].mean() > 25))
        # border: all four outer bands the same flat colour
        b = max(2, int(0.025 * min(h, w)))
        sides = [f[:b], f[-b:], f[:, :b], f[:, -b:]]
        cols = np.array([s.reshape(-1, 3).mean(axis=0) for s in sides])
        flat = all(s.reshape(-1, 3).std(axis=0).max() < 6 for s in sides)
        same = np.abs(cols - cols.mean(axis=0)).max() < 10
        inner = f[b * 3:-b * 3, b * 3:-b * 3].reshape(-1, 3).std(axis=0).max() > 20
        borders.append(cols.mean(axis=0).tolist() if flat and same and inner and cols.mean() > 12 else None)
        # vignette: corners vs centre, plus smooth fall-off along the diagonal
        cs = int(0.15 * min(h, w))
        corners = np.mean([g[:cs, :cs].mean(), g[:cs, -cs:].mean(), g[-cs:, :cs].mean(), g[-cs:, -cs:].mean()])
        centre = g[h // 2 - cs:h // 2 + cs, w // 2 - cs:w // 2 + cs].mean()
        vig.append(corners / max(1.0, centre))
        # glow: halo width around highlights
        bright = (g > 235).astype(np.uint8)
        if 0.002 < bright.mean() < 0.2:
            ring = cv2.dilate(bright, np.ones((9, 9), np.uint8)) - bright
            glow.append(float(g[ring > 0].mean() / 255))
        # light leaks: warm wash on one side compared with the frame's own colour
        warm = f[..., 0].astype(np.float32) - f[..., 2].astype(np.float32)
        edges = [warm[:, : w // 4].mean(), warm[:, -w // 4:].mean(), warm[: h // 4].mean()]
        warm_hist.append((max(edges) - float(warm[h // 4:-h // 4, w // 4:-w // 4].mean()), float(g[:, :w // 4].mean())))
        prev = g
    n = max(1, len(vig))
    # grain: pairs of consecutive frames; noise that changes every frame in flat, still areas
    from .elements import _grab

    for t in np.linspace(0.5, max(0.6, dur - 1.0), 12):
        pair = _grab(proxy, [float(t), float(t) + 1.0 / 30], W, H)
        if len(pair) < 2:
            continue
        a, b_ = (cv2.cvtColor(x[cy:cy + ch, cx:cx + cw], cv2.COLOR_RGB2GRAY).astype(np.float32) for x in pair)
        ba, bb = cv2.GaussianBlur(a, (7, 7), 2), cv2.GaussianBlur(b_, (7, 7), 2)
        still_flat = (np.abs(ba - bb) < 1.5) & (np.hypot(cv2.Sobel(ba, cv2.CV_32F, 1, 0), cv2.Sobel(ba, cv2.CV_32F, 0, 1)) < 6) \
            & (ba > 30) & (ba < 225)
        if still_flat.mean() > 0.03:
            grain.append(float(((a - ba) - (b_ - bb))[still_flat].std()))
    if framed and len(band_cols) >= 0.6 * n:
        col = np.median(band_cols, axis=0)
        wide = cw / ch >= 2.0 and cw == W
        if col.max() < 20 and wide:
            bars = [True] * n
        elif cw < W and ch < H and (W - cw) / W < 0.16:
            borders = [col.tolist()] * n
    bcols = [c for c in borders if c]
    wh = np.array(warm_hist) if warm_hist else np.zeros((0, 2))
    leak_frames = int(np.sum(wh[:, 0] > np.percentile(wh[:, 0], 25) + 22)) if len(wh) >= 8 else 0
    result = {"duration": dur, "frames": n,
              "bars": round(float(np.mean(bars)) if bars else 0.0, 3),
              "border": round(len(bcols) / n, 3),
              "border_color": "#{:02X}{:02X}{:02X}".format(*[int(v) for v in np.median(bcols, axis=0)]) if bcols else None,
              "vignette": round(float(np.median(vig)) if vig else 1.0, 3),
              "vignette_share": round(float(np.mean(np.array(vig) < 0.72)) if vig else 0.0, 3),
              "glow": 0.0,
              "grain": round(float(np.median(grain)) if grain else 0.0, 3),
              "leak_share": round(leak_frames / n, 3)}
    db.cache_put(file_hash, STAGE, VERSION, result)
    return result


def summarize(refs: list[dict]) -> dict:
    if not refs:
        return {}
    w = np.array([r["frames"] for r in refs], float)
    avg = lambda k: float(np.average([r[k] for r in refs], weights=w))  # noqa: E731
    cols = [r["border_color"] for r in refs if r.get("border_color")]
    return {"bars": round(avg("bars"), 3), "border": round(avg("border"), 3), "border_color": cols[0] if cols else "#FFFFFF",
            "vignette": round(avg("vignette"), 3), "vignette_share": round(avg("vignette_share"), 3),
            "glow": round(avg("glow"), 3), "grain": round(avg("grain"), 3), "leak_share": round(avg("leak_share"), 3)}


ENABLE_AT = {"bars": 0.6, "border": 0.6, "vignette_share": 0.6, "glow": 9.0, "grain": 1.0, "leak_share": 9.0}   # glow / leaks: manual only


def default_look(summary: dict | None) -> dict:
    """The look to apply to an edit (editable `doc["look"]`)."""
    s = summary or {}
    return {
        "bars": s.get("bars", 0) >= ENABLE_AT["bars"],
        "border": ({"color": s.get("border_color") or "#FFFFFF", "size": 0.03}
                   if s.get("border", 0) >= ENABLE_AT["border"] else None),
        "vignette": round(float(np.clip((0.85 - s.get("vignette", 1.0)) * 3, 0.3, 1.0)), 2)
        if s.get("vignette_share", 0) >= ENABLE_AT["vignette_share"] else 0.0,
        "glow": 0.5 if s.get("glow", 0) >= ENABLE_AT["glow"] else 0.0,
        "grain": round(float(np.clip((s.get("grain", 0) - 0.6) / 1.2, 0.3, 1.0)), 2)
        if s.get("grain", 0) >= ENABLE_AT["grain"] else 0.0,
        "leaks": s.get("leak_share", 0) >= ENABLE_AT["leak_share"],
    }


def filters(look: dict | None, W: int, H: int) -> list[str]:
    """FFmpeg filters (one linear chain) for a look."""
    lk = look or {}
    out = []
    if lk.get("glow"):
        s = float(lk["glow"])
        out.append(f"unsharp=lx=13:ly=13:la={-0.6 * s:.2f},eq=brightness={0.03 * s:.3f}:contrast={1 - 0.06 * s:.3f}")
    if lk.get("leaks"):
        out.append("eq=brightness='0.07*max(0,sin(t*0.7))':eval=frame,colorbalance=rs=0.07:gs=0.02:bs=-0.06")
    if lk.get("vignette"):
        out.append(f"vignette=angle={0.35 + 0.45 * float(lk['vignette']):.3f}")
    if lk.get("grain"):
        out.append(f"noise=alls={int(6 + 18 * float(lk['grain']))}:allf=t+u")
    if lk.get("bars"):
        bh = max(2, int((H - W / 2.35) / 2)) if W / H < 2.3 else int(0.06 * H)
        out.append(f"drawbox=x=0:y=0:w=iw:h={bh}:color=black:t=fill,drawbox=x=0:y=ih-{bh}:w=iw:h={bh}:color=black:t=fill")
    if lk.get("border"):
        b = lk["border"]
        px = max(2, int(float(b.get("size", 0.03)) * min(W, H)))
        col = (b.get("color") or "#FFFFFF").replace("#", "0x")
        out.append(f"scale={W - 2 * px}:{H - 2 * px},pad={W}:{H}:{px}:{px}:color={col}")
    return out


def explain(s: dict) -> list[str]:
    lk = default_look(s)
    bits = []
    if lk["bars"]:
        bits.append("cinematic black bars")
    if lk["border"]:
        bits.append("a border around the picture")
    if lk["vignette"]:
        bits.append("a vignette (darker corners)")
    if lk["glow"]:
        bits.append("a soft glow")
    if lk["grain"]:
        bits.append("film grain")
    if lk["leaks"]:
        bits.append("light leaks")
    return [("Picture look: " + ", ".join(bits) + ".")] if bits else []
