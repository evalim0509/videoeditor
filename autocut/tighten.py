"""Stage: tighten clips — cut filler words ("um", "uh"…) and long pauses out of speech.

Always on (user preference). A clip is split into pieces at:
- pauses longer than `max_pause` between words (the cut keeps a short natural breath on both
  sides, so cuts sit in the silence between words — never mid-word);
- filler words, removed together with the silence around them.
Gaps where people laugh are kept (the laugh is the point). Clips without speech (scenery,
B-roll) are left alone. Each piece stays a normal clip in the timeline, so a cut you don't like
can be undone in the editor by trimming the pieces back out.
"""

from __future__ import annotations

import re

FILLERS = {"um", "uh", "umm", "uhm", "erm", "er", "ah", "eh", "hmm", "mm", "mhm"}
MAX_PAUSE = 0.6      # seconds of silence between words before it is cut
KEEP_BEFORE = 0.10   # breath kept before the next word
KEEP_AFTER = 0.15    # tail kept after the previous word
MIN_PIECE = 0.35


def _norm(w: str) -> str:
    return re.sub(r"[^a-z]", "", w.lower())


def tighten_clip(clip: dict, words: list[dict], laughter=None, *, max_pause: float = MAX_PAUSE) -> list[dict]:
    """Split one clip ({hash,start,end,...}) into the pieces worth keeping."""
    s, e = clip["start"], clip["end"]
    ws = [w for w in words if w["end"] > s + 0.01 and w["start"] < e - 0.01]
    if len(ws) < 2:
        return [clip]
    keep = [w for w in ws if _norm(w["word"]) not in FILLERS]
    if not keep:
        return [clip]

    def laughing(a: float, b: float) -> bool:
        if laughter is None or not len(laughter):
            return False
        seg = laughter[int(a):int(b) + 1]
        return len(seg) > 0 and float(seg.max()) >= max(0.1, 0.4 * float(laughter.max()))

    pieces, cur_start = [], s
    for prev, nxt in zip(keep, keep[1:]):
        gap_a, gap_b = prev["end"], nxt["start"]
        filler_between = any(prev["end"] - 0.01 <= w["start"] and w["end"] <= nxt["start"] + 0.01
                             and _norm(w["word"]) in FILLERS for w in ws)
        too_long = gap_b - gap_a > max_pause
        if (too_long or filler_between) and not laughing(gap_a, gap_b) and gap_b - gap_a > KEEP_AFTER + KEEP_BEFORE + 0.05:
            pieces.append((cur_start, gap_a + KEEP_AFTER))
            cur_start = gap_b - KEEP_BEFORE
    pieces.append((cur_start, e))
    out = []
    for k, (a, b) in enumerate(pieces):
        a, b = max(s, a), min(e, b)
        if b - a < MIN_PIECE:
            continue
        piece = {**clip, "start": round(a, 3), "end": round(b, 3)}
        if k > 0 and "id" in clip:
            piece["id"] = f"{clip['id']}_{k}"
        out.append(piece)
    return out or [clip]


def tighten(clips: list[dict], *, max_pause: float = MAX_PAUSE) -> list[dict]:
    from .corrections import effective_transcript
    from .select import FileAnalysis

    out, cache = [], {}
    for c in clips:
        if c.get("mute") or c.get("speed", 1.0) != 1.0:
            out.append(c)
            continue
        if c["hash"] not in cache:
            words = (effective_transcript(c["hash"]) or {}).get("words", [])
            try:
                lau = FileAnalysis(c["hash"]).scores["laughter"]
            except Exception:
                lau = None
            cache[c["hash"]] = (words, lau)
        words, lau = cache[c["hash"]]
        out += tighten_clip(c, words, lau, max_pause=max_pause)
    return out
