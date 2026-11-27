"""Stage: how the reference videos are *cut* (stage "cutting_ref", CLI `autocut cutting <refs>`).

Per reference:
- hook          a cold open: a moment before the intro title (title appears after ≥ 2.5 s)
- B-roll        while someone talks, how much of the time the picture shows no face (cutaways /
                voice-over) — PANNs speech score + face detection per second
- split screen  a straight divider down the middle with different video on each side
- speed         per shot without speech: dense optical flow at 10 fps → speed-ups/timelapse (big,
                jerky motion) and slow motion (moving, but unusually smooth: hand-shake slowed down)
- freeze frames the picture stops dead (identical frames ≥ 0.6 s) mid-video while sound goes on
- transitions   at each cut (15 fps around it): dip to black / white, whip (strong sideways motion
                blur across the cut), zoom (strong expansion across the cut), glitch (colour channels
                split), dissolve (the middle frame is a mix of both shots)
- montage       runs of ≥ 4 short shots (≤ 1.5 s) over music without talking
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from . import db

VERSION = "2"
STAGE = "cutting_ref"


def _shot_motion(proxy: Path, W: int, H: int, crop, a: float, b: float) -> dict | None:
    """Optical-flow statistics of one shot (10 fps, 160 px wide)."""
    import cv2

    from .elements import _grab_span

    cw, ch, cx, cy = crop
    frames = _grab_span(proxy, a + 0.1, min(b - 0.1, a + 4.0), 10.0, W, H)
    if len(frames) < 6:
        return None
    small = [cv2.resize(cv2.cvtColor(f[cy:cy + ch, cx:cx + cw], cv2.COLOR_RGB2GRAY), (160, int(160 * ch / cw)))
             for _, f in frames]
    v, mags, diffs = [], [], []
    sharp = float(np.median([cv2.Laplacian(x, cv2.CV_32F).var() for x in small]))
    for p, q in zip(small, small[1:]):
        fl = cv2.calcOpticalFlowFarneback(p, q, None, 0.5, 2, 9, 2, 5, 1.1, 0)
        v.append(fl.reshape(-1, 2).mean(axis=0))
        mags.append(float(np.linalg.norm(fl, axis=2).mean()))
        diffs.append(float(np.abs(p.astype(np.int16) - q).mean()))
    v = np.array(v)
    speed = float(np.mean(mags))
    jerk = float(np.mean(np.linalg.norm(np.diff(v, axis=0), axis=1)) / (np.mean(np.linalg.norm(v, axis=1)) + 0.05))
    return {"t0": round(a, 2), "t1": round(b, 2), "motion": round(speed, 3), "jerk": round(jerk, 3),
            "change": round(float(np.mean(diffs)), 2), "sharp": round(sharp, 1)}


def _transition(proxy: Path, W: int, H: int, crop, c: float) -> str | None:
    """What happens at one cut."""
    import cv2

    from .elements import _grab_span

    cw, ch, cx, cy = crop
    frames = _grab_span(proxy, max(0.0, c - 0.6), c + 0.6, 15.0, W, H)
    if len(frames) < 12:
        return None
    rgb = [f[cy:cy + ch, cx:cx + cw] for _, f in frames]
    g = [cv2.resize(cv2.cvtColor(f, cv2.COLOR_RGB2GRAY), (160, int(160 * ch / cw))).astype(np.float32) for f in rgb]
    luma = np.array([x.mean() / 255 for x in g])
    k = int(np.argmin(np.abs(np.array([t for t, _ in frames]) - c)))
    lo, hi = max(0, k - 3), min(len(g), k + 4)
    edge = max(luma[:3].mean(), luma[-3:].mean())
    # dips: darkest / brightest moment around the cut, far from both sides, lasting ≥ 2 frames
    if luma[lo:hi].min() < 0.06 and edge > 0.15 and np.sum(luma[max(0, k - 5):k + 6] < 0.5 * edge) >= 3:
        return "dip_black"
    if luma[lo:hi].max() > min(0.97, max(luma[:3].mean(), luma[-3:].mean()) + 0.3) and np.sum(luma[lo:hi] > 0.85) >= 2:
        return "dip_white"
    # motion across the cut
    hor, div = [], []
    for p, q in zip(g[lo:hi], g[lo + 1:hi]):
        fl = cv2.calcOpticalFlowFarneback(p, q, None, 0.5, 2, 9, 2, 5, 1.1, 0)
        hor.append(abs(float(fl[..., 0].mean())))
        div.append(float(np.mean(np.gradient(fl[..., 0], axis=1) + np.gradient(fl[..., 1], axis=0))))
    blur = [cv2.Laplacian(x, cv2.CV_32F).var() for x in g]
    sharp = np.median(np.r_[blur[:3], blur[-3:]])
    # whip: smeared sideways (horizontal detail gone, vertical detail kept) or a fast pan + blur
    dirn = [np.abs(np.diff(x, axis=1)).mean() / (np.abs(np.diff(x, axis=0)).mean() + 1e-3) for x in g]
    sides = min(np.median(dirn[:3]), np.median(dirn[-3:]))   # lower than both shots' own look
    if (hor and max(hor) > 4.0 and min(blur[lo:hi]) < 0.35 * sharp) or min(dirn[lo:hi]) < 0.7 * sides:
        return "whip"
    if div and max(div) > 0.08 and min(blur[lo:hi]) < 0.5 * sharp:
        return "zoom"
    # glitch: red and blue channels shifted against each other
    def rb_shift(f):
        r = cv2.resize(f[..., 0], (160, int(160 * ch / cw))).astype(np.float32)
        b_ = cv2.resize(f[..., 2], (160, int(160 * ch / cw))).astype(np.float32)
        return abs(cv2.phaseCorrelate(r, b_)[0][0])

    shifts = [rb_shift(f) for f in rgb[lo:hi]]
    normal = max(rb_shift(f) for f in rgb[:3] + rgb[-3:])
    if shifts and max(shifts) > 1.5 and normal < 0.5:   # channels split only at the cut
        return "glitch"
    # dissolve: a frame in the middle is the average of before and after
    if k - 3 >= 0 and k + 3 < len(g):
        a_, b_, m = g[k - 3], g[k + 3], g[k]
        mix = 0.5 * (a_ + b_)
        e_mix = np.abs(m - mix).mean()
        e_side = min(np.abs(m - a_).mean(), np.abs(m - b_).mean())
        if e_mix < 0.55 * e_side and np.abs(a_ - b_).mean() > 12:
            return "dissolve"
    return None


def _freezes(proxy: Path, W: int, H: int, crop, dur: float) -> list[float]:
    import cv2

    from .visual import iter_frames

    cw, ch, cx, cy = crop
    out, prev, run, t_run = [], None, 0, 0.0
    for t, f in iter_frames(proxy, 10.0, W, H):
        g = cv2.resize(cv2.cvtColor(f[cy:cy + ch, cx:cx + cw], cv2.COLOR_RGB2GRAY), (160, int(160 * ch / cw))).astype(np.int16)
        if prev is not None and np.abs(g - prev).mean() < 0.6 and g.std() > 18:
            run += 1
            if run == 1:
                t_run = t
            if run == 6 and 1.0 < t_run < dur - 2.0:
                out.append(round(t_run, 2))
        else:
            run = 0
        prev = g
    return out


def measure_cutting(file_hash: str, *, force: bool = False) -> dict:
    if not force:
        cached = db.cache_get(file_hash, STAGE, VERSION)
        if cached is not None:
            return cached
    from .audio import analyze as audio_analyze
    from .shots import shots as shot_detect
    from .style import detect_crop
    from .visual import _proxy_dims, detect_faces

    media = db.get_media(file_hash)
    proxy = Path(media["proxy_path"])
    dur = float(media["meta"]["duration"])
    W, H = _proxy_dims(media)
    crop = detect_crop(proxy, dur, W, H) or (W, H, 0, 0)
    cuts = shot_detect(file_hash)["cuts"]
    sc = audio_analyze(file_hash)["scores"]
    speech = np.asarray(sc["speech"], float)
    musicv = np.asarray(sc["music"], float)
    faces = np.asarray(detect_faces(file_hash)["per_second"]["count"], float)
    n = min(len(speech), len(faces))
    talking = speech[:n] >= 0.5
    broll = float(np.mean(faces[:n][talking] == 0)) if talking.sum() >= 5 else 0.0
    bounds = [0.0] + list(cuts) + [dur]
    shots = list(zip(bounds, bounds[1:]))
    # motion per shot without talking
    motion = []
    for a, b in shots:
        if b - a < 1.0:
            continue
        m = _shot_motion(proxy, W, H, crop, a, b)
        if m:
            sp = speech[int(a):max(int(a) + 1, int(b))]
            m["speech"] = round(float(np.mean(sp)) if len(sp) else 0.0, 2)
            motion.append(m)
    # transitions
    trans = []
    for c in cuts:
        kind = _transition(proxy, W, H, crop, c)
        if kind:
            trans.append({"t": round(c, 2), "kind": kind})
    for t in _dissolves(proxy, W, H, crop):   # gradual mixes aren't found as cuts
        if all(abs(t - c) > 1.0 for c in cuts):
            trans.append({"t": round(t, 2), "kind": "dissolve"})
    # montage runs
    runs, cur = [], []
    for a, b in shots:
        quiet = float(np.mean(speech[int(a):max(int(a) + 1, int(b))] if int(a) < len(speech) else [1.0])) < 0.4
        mus = float(np.mean(musicv[int(a):max(int(a) + 1, int(b))] if int(a) < len(musicv) else [0.0])) >= 0.3
        if b - a <= 1.5 and quiet and mus:
            cur.append((a, b))
        else:
            if len(cur) >= 4:
                runs.append({"t0": round(cur[0][0], 2), "t1": round(cur[-1][1], 2), "shots": len(cur),
                             "shot_len": round(float(np.median([y - x for x, y in cur])), 2)})
            cur = []
    if len(cur) >= 4:
        runs.append({"t0": round(cur[0][0], 2), "t1": round(cur[-1][1], 2), "shots": len(cur),
                     "shot_len": round(float(np.median([y - x for x, y in cur])), 2)})
    result = {"duration": dur, "cuts": len(cuts), "broll_share": round(broll, 3), "talk_seconds": int(talking.sum()),
              "motion": motion, "transitions": trans, "freezes": _freezes(proxy, W, H, crop, dur),
              "montages": runs, "split_screen": _split_screen(proxy, W, H, crop, dur)}
    db.cache_put(file_hash, STAGE, VERSION, result)
    return result


def _dissolves(proxy: Path, W: int, H: int, crop) -> list[float]:
    """Times where a frame is a half-and-half mix of the shots 0.4 s before and after."""
    import cv2

    from .visual import iter_frames

    cw, ch, cx, cy = crop
    buf, out = [], []
    for t, f in iter_frames(proxy, 10.0, W, H):
        g = cv2.resize(cv2.cvtColor(f[cy:cy + ch, cx:cx + cw], cv2.COLOR_RGB2GRAY), (96, int(96 * ch / cw))).astype(np.float32)
        buf = (buf + [(t, g)])[-9:]
        if len(buf) < 9:
            continue
        a, m, b = buf[0][1], buf[4][1], buf[8][1]
        apart = np.abs(a - b).mean()
        if apart < 20:
            continue
        e_mix = np.abs(m - 0.5 * (a + b)).mean()
        e_side = min(np.abs(m - a).mean(), np.abs(m - b).mean())
        # steady change through the middle (not a hard cut: those jump in one frame)
        steps = [np.abs(buf[i + 1][1] - buf[i][1]).mean() for i in range(8)]
        if e_mix < 0.35 * e_side and max(steps) < 0.45 * apart:
            if not out or buf[4][0] - out[-1] > 1.0:
                out.append(buf[4][0])
    return out


def _split_screen(proxy: Path, W: int, H: int, crop, dur: float) -> float:
    """Share of sampled frames with a straight divider down/across the middle and different
    content on each side."""
    import cv2

    from .visual import iter_frames

    cw, ch, cx, cy = crop
    hits = total = 0
    for _, f in iter_frames(proxy, min(1.0, 60 / max(1.0, dur)), W, H, offset=0.5):
        g = cv2.cvtColor(f[cy:cy + ch, cx:cx + cw], cv2.COLOR_RGB2GRAY).astype(np.float32)
        total += 1
        for axis in (1, 0):
            prof = np.abs(np.diff(g, axis=axis)).mean(axis=1 - axis)
            m = len(prof) // 2
            win = prof[m - len(prof) // 40: m + len(prof) // 40]
            if len(win) and win.max() > 6 * np.median(prof) and win.max() > 25:
                hits += 1
                break
    return round(hits / max(1, total), 3)


def _speed_kinds(motion: list[dict]) -> tuple[int, int]:
    """(# speed-up shots, # slow-motion shots), relative to the reference's own shots.

    Handheld footage jitters several times a second. Sped up, that jitter becomes big and jerky
    frame to frame; slowed down, it becomes smooth (low "jerk") although things still move."""
    if not motion:
        return 0, 0
    med_m = float(np.median([m["motion"] for m in motion])) if len(motion) >= 4 else 0.5
    med_j = float(np.median([m["jerk"] for m in motion])) if len(motion) >= 4 else 0.55
    med_s = float(np.median([m.get("sharp", 0) for m in motion])) if len(motion) >= 4 else 0.0
    # sped up = big jumps between frames that are still sharp (fast handheld footage smears instead)
    fast = sum(1 for m in motion if m["motion"] > max(1.0, 1.8 * med_m) and m["jerk"] > max(0.85, 1.5 * med_j)
               and m.get("sharp", 0) >= 0.8 * med_s)
    slow = sum(1 for m in motion if m.get("speech", 0) < 0.5 and m["motion"] > 0.12
               and m["jerk"] < min(0.3, 0.45 * med_j))
    return fast, slow


def summarize(refs: list[dict], elements_refs: list[dict] | None = None) -> dict:
    if not refs:
        return {}
    minutes = max(1e-6, sum(r["duration"] for r in refs) / 60)
    cuts = max(1, sum(r["cuts"] for r in refs))
    kinds: dict[str, int] = {}
    for r in refs:
        for t in r["transitions"]:
            kinds[t["kind"]] = kinds.get(t["kind"], 0) + 1
    talk = sum(r["talk_seconds"] for r in refs) or 1
    fast = slow = 0
    for r in refs:
        f, s = _speed_kinds(r["motion"])
        fast += f
        slow += s
    hooks = 0
    if elements_refs:
        from .elements import classify_roles

        for e in elements_refs:
            roles = classify_roles(e["texts"], e["duration"])
            intro = [e["texts"][i] for i in roles.get("intro", [])]
            hooks += bool(intro and min(t["t0"] for t in intro) >= 2.5)
    mont = [m for r in refs for m in r["montages"]]
    return {
        "hook_share": round(hooks / len(refs), 2),
        "broll_share": round(sum(r["broll_share"] * r["talk_seconds"] for r in refs) / talk, 3),
        "split_share": round(float(np.mean([r["split_screen"] for r in refs])), 3),
        # one stray shot isn't a habit: speed changes need ≥ 2 shots
        "speedups_per_minute": round(fast / minutes, 2) if fast >= 2 else 0.0,
        "slowmo_per_minute": round(slow / minutes, 2) if slow >= 2 else 0.0,
        "freezes_per_minute": round(sum(len(r["freezes"]) for r in refs) / minutes, 2),
        "transition_rate": round(sum(kinds.values()) / cuts, 3), "transition_kinds": kinds,
        "montages_per_minute": round(len(mont) / minutes, 2),
        "montage_shot_len": round(float(np.median([m["shot_len"] for m in mont])), 2) if mont else 0.8,
        "montage_shots": int(np.median([m["shots"] for m in mont])) if mont else 5,
    }


ENABLE_AT = {"hook_share": 0.5, "broll_share": 0.3, "split_share": 0.15, "speedups_per_minute": 0.5,
             "slowmo_per_minute": 1.0, "freezes_per_minute": 0.4, "transition_rate": 0.15,
             "montages_per_minute": 0.2}


def enabled(summary: dict | None) -> dict:
    s = summary or {}
    return {"hook": s.get("hook_share", 0) >= ENABLE_AT["hook_share"],
            "broll": s.get("broll_share", 0) >= ENABLE_AT["broll_share"],
            "split": s.get("split_share", 0) >= ENABLE_AT["split_share"],
            "speedup": s.get("speedups_per_minute", 0) >= ENABLE_AT["speedups_per_minute"],
            "slowmo": s.get("slowmo_per_minute", 0) >= ENABLE_AT["slowmo_per_minute"],
            "freeze": s.get("freezes_per_minute", 0) >= ENABLE_AT["freezes_per_minute"],
            "transitions": s.get("transition_rate", 0) >= ENABLE_AT["transition_rate"],
            "montage": s.get("montages_per_minute", 0) >= ENABLE_AT["montages_per_minute"]}


def explain(s: dict) -> list[str]:
    if not s:
        return []
    on = enabled(s)
    out = []
    if on["hook"]:
        out.append("Opens with a hook: a moment from later before the title.")
    if on["broll"]:
        out.append(f"Cuts away to other shots while talking ({s['broll_share']:.0%} of the talking).")
    if on["split"]:
        out.append("Uses split screen.")
    if on["speedup"]:
        out.append("Speeds some shots up (timelapse).")
    if on["slowmo"]:
        out.append("Uses slow motion.")
    if on["freeze"]:
        out.append("Uses freeze frames.")
    if on["transitions"]:
        names = {"dip_black": "fades through black", "dip_white": "fades through white", "whip": "whip pans",
                 "zoom": "zoom transitions", "glitch": "glitch transitions", "dissolve": "dissolves"}
        top = sorted(s["transition_kinds"].items(), key=lambda kv: -kv[1])[:2]
        out.append("Transitions: " + " and ".join(names.get(k, k) for k, _ in top) +
                   f" on {s['transition_rate']:.0%} of cuts.")
    if on["montage"]:
        out.append(f"Has quick montages ({s['montage_shots']} shots of ~{s['montage_shot_len']:.1f} s over music).")
    return out
