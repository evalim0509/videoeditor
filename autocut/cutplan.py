"""Cutting elements for an edit, following the references (see cutting.py):

- hook          the best moment of the edit shown first, before the intro title
- montage       a quick run of short, muted shots over the music (speed-ups / slow motion inside
                it when the references use them)
- freeze frame  the picture holds for a moment right after the funniest line
- transitions   dip to black / white, whip, glitch, zoom at cuts between moments, in the
                references' proportions and rate
- B-roll        while you talk for a while, the picture cuts away to a shot without faces from your
                footage (your voice continues)

Each one is plain data on the timeline (clip fields `hook`, `montage`, `mute`, `speed`, `freeze`,
`transition`; `videos` items for B-roll) — all changeable in the editor.
"""

from __future__ import annotations

import uuid
from typing import Callable

import numpy as np

from .options import RenderOptions


def _cid() -> str:
    return f"c{uuid.uuid4().hex[:8]}"


def switches(profile, opts: RenderOptions) -> dict:
    from .cutting import enabled

    on = enabled((profile.cutting if profile else None) or {})
    for key, opt in (("hook", opts.hook), ("broll", opts.broll), ("freeze", opts.freeze_frames),
                     ("transitions", opts.transitions), ("montage", opts.montage)):
        if opt is not None:
            on[key] = opt
    if opts.speed_ramps is not None:
        on["speedup"] = on["slowmo"] = opts.speed_ramps
    return on


def _used(clips: list[dict], h: str) -> list[tuple[float, float]]:
    return [(c["start"], c["end"]) for c in clips if c["hash"] == h]


def _quiet_seconds(fa, used: list[tuple[float, float]], faces_ok: bool) -> list[int]:
    """Seconds without speech (and ideally without faces), not already in the edit."""
    out = []
    words = [(w["start"], w["end"]) for w in fa.words]
    for s in range(1, max(1, int(fa.duration) - 2)):
        if any(a - 1 < s < b + 1 for a, b in used):
            continue
        if any(a < s + 1.2 and b > s - 0.2 for a, b in words):
            continue
        if fa.scores["speech"][min(s, len(fa.scores["speech"]) - 1)] > 0.5:
            continue
        if not faces_ok and fa.face_area[min(s, len(fa.face_area) - 1)] > 0.01:
            continue
        out.append(s)
    return out


def _diverse(fa_by_hash: dict, cands: list[tuple[str, int]], n: int, min_gap: float = 3.0) -> list[tuple[str, int]]:
    """Pick n candidate seconds that look different from each other (CLIP) and have energy."""
    picked: list[tuple[str, int]] = []
    while len(picked) < n and cands:
        best, best_score = None, -1e9
        for h, s in cands:
            if any(h == ph and abs(s - ps) < min_gap for ph, ps in picked):
                continue
            fa = fa_by_hash[h]
            e = fa.emb[min(s, len(fa.emb) - 1)] if len(fa.emb) else np.zeros(1)
            dist = min((1 - float(e @ fa_by_hash[ph].emb[min(ps, len(fa_by_hash[ph].emb) - 1)])
                        for ph, ps in picked), default=1.0) if len(fa.emb) else 1.0
            score = dist + 0.3 * float(fa.scores["energy"][min(s, len(fa.scores["energy"]) - 1)])
            if score > best_score:
                best, best_score = (h, s), score
        if best is None:
            break
        picked.append(best)
    return picked


def plan(doc: dict, profile, opts: RenderOptions, fa: Callable, target: float | None = None) -> None:
    """Apply the cutting elements to doc["clips"] / doc["videos"] in place."""
    from .timeline import expressive_moments

    on = switches(profile, opts)
    cut = (profile.cutting if profile else None) or {}
    clips = doc["clips"]
    if not clips:
        return
    hashes = list(dict.fromkeys(c["hash"] for c in clips))
    fas = {h: fa(h) for h in hashes}
    total = sum(c["end"] - c["start"] for c in clips)

    # freeze frame after the funniest line
    if on["freeze"]:
        moments = [m for m in expressive_moments(doc, fa) if m["mood"] == "laughter"] or expressive_moments(doc, fa)[:1]
        for m in moments[:1]:
            c = m["clip"]
            f = fas[c["hash"]]
            t = f.safe_after(m["t"] + 0.3, c["end"])
            i = clips.index(c)
            if c["end"] - t > 0.4:
                rest = {**c, "id": f"{c['id']}_f", "start": round(t, 3)}
                clips.insert(i + 1, rest)
                c["end"] = round(t, 3)
            c["freeze"] = 0.8

    # hook: the best moment again at the very start
    if on["hook"] and total >= 20:
        m = expressive_moments(doc, fa)[:1]
        if m:
            c = m[0]["clip"]
            f = fas[c["hash"]]
            a = f.safe_before(max(c["start"], m[0]["t"] - 1.5), c["start"])
            b = f.safe_after(min(c["end"], m[0]["t"] + 1.5), c["end"])
            if b - a >= 1.2:
                clips.insert(0, {"id": _cid(), "hash": c["hash"], "start": round(a, 3), "end": round(b, 3),
                                 "text": "", "reason": "Hook: the best moment first (like your references)",
                                 "hook": True})

    # montage of quick muted shots over the music
    if on["montage"]:
        n = int(np.clip(cut.get("montage_shots", 5), 4, 8))
        shot = float(np.clip(cut.get("montage_shot_len", 0.8), 0.5, 1.5))
        cands = [(h, s) for h in hashes for s in _quiet_seconds(fas[h], _used(clips, h), faces_ok=False)]
        if len(cands) < n:
            cands += [(h, s) for h in hashes for s in _quiet_seconds(fas[h], _used(clips, h), faces_ok=True)]
        picks = _diverse(fas, cands, n)
        if len(picks) >= 3:
            mont = []
            for k, (h, s) in enumerate(sorted(picks, key=lambda p: (hashes.index(p[0]), p[1]))):
                speed = 1.0
                if on["speedup"] and k == 1:
                    speed = 2.0
                elif on["slowmo"] and k == len(picks) - 1:
                    speed = 0.5
                src = shot * speed
                start = min(float(s), fas[h].duration - src - 0.1)
                mont.append({"id": _cid(), "hash": h, "start": round(start, 3), "end": round(start + src, 3),
                             "text": "", "reason": "Montage shot (like your references)", "mute": True,
                             "montage": True, "speed": speed})
            at = 1 + sum(1 for c in clips[:2] if c.get("hook"))
            at = min(at, len(clips))
            clips[at:at] = mont

    # hook / montage / freeze add time: drop the weakest moments to stay near the requested length
    if target:
        def length() -> float:
            return sum((c["end"] - c["start"]) / c.get("speed", 1.0) + c.get("freeze", 0.0) for c in clips)

        scores: dict[str, float] = {}
        for m in expressive_moments(doc, fa):
            g = m["clip"]["id"].split("_")[0]
            scores[g] = max(scores.get(g, 0.0), m["score"])
        special = {c["id"].split("_")[0] for c in clips if c.get("hook") or c.get("montage") or c.get("freeze")}
        groups = [g for g in dict.fromkeys(c["id"].split("_")[0] for c in clips) if g not in special]
        groups = groups[1:-1] if len(groups) > 2 else []   # keep the opening and the ending
        for g in sorted(groups, key=lambda g: scores.get(g, 0.0)):
            if length() <= target * 1.05:
                break
            size = sum(c["end"] - c["start"] for c in clips if c["id"].split("_")[0] == g)
            if length() - size < target * 0.9:
                continue
            clips[:] = [c for c in clips if c["id"].split("_")[0] != g]

    # transitions at cuts between different moments (not inside a tightened sentence or a montage)
    if on["transitions"]:
        kinds = cut.get("transition_kinds") or {"dip_black": 1}
        kinds = {("dip_black" if k == "dissolve" else k): v for k, v in kinds.items()}
        order = [k for k, _ in sorted(kinds.items(), key=lambda kv: -kv[1])]
        bounds = [i for i in range(1, len(clips))
                  if not (clips[i].get("montage") and clips[i - 1].get("montage"))
                  and clips[i]["id"].split("_")[0] != clips[i - 1]["id"].split("_")[0]]
        rate = cut.get("transition_rate") or 0.3
        k = max(1, int(round(rate * len(bounds)))) if bounds else 0
        step = len(bounds) / k if k else 1
        for j in range(k):
            i = bounds[int(j * step)]
            kind = order[j % len(order)]
            clips[i]["transition"] = {"kind": kind, "dur": 0.4 if kind.startswith("dip") else 0.25}

    # B-roll cutaways while you talk for a while
    doc.setdefault("videos", [])
    if on["broll"]:
        share = float(cut.get("broll_share", 0.3) or 0.3)
        talking = [c for c in clips if not c.get("mute") and c["end"] - c["start"] >= 5.0]
        n = max(1 if talking else 0, int(round(share * sum(c["end"] - c["start"] for c in talking) / 6.0)))
        cands = [(h, s) for h in hashes for s in _quiet_seconds(fas[h], _used(clips, h), faces_ok=False)]
        if len(cands) < n:   # few shots without faces: any moment without talking will do
            cands += [(h, s) for h in hashes for s in _quiet_seconds(fas[h], _used(clips, h), faces_ok=True)]
        picks = _diverse(fas, cands, min(n, len(talking)), min_gap=4.0)
        for c, (h, s) in zip(sorted(talking, key=lambda c: -(c["end"] - c["start"])), picks):
            L = c["end"] - c["start"]
            dur = float(min(2.5, L * 0.4))
            doc["videos"].append({"id": f"v{uuid.uuid4().hex[:8]}", "clip": c["id"], "offset": round(L * 0.35, 3),
                                  "dur": round(dur, 3), "hash": h, "from": float(s), "mode": "full",
                                  "x": 0.5, "y": 0.5, "w": 1.0, "auto": True, "edited": False})


def distinct_look(profile) -> bool:
    """Do the references have a colour grade worth copying? (user preference: match the grade
    when the references have a distinct look)"""
    if not profile or not profile.lab_mean:
        return False
    return bool(abs(profile.warmth) > 6 or abs(profile.lab_mean[1]) > 4 or profile.saturation < 0.22
                or profile.saturation > 0.5 or profile.contrast < 0.16 or profile.contrast > 0.28)
