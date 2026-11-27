"""Vlog text elements for an edit, in the style of the references (see elements.py):

- intro title     the edit's title at the start (your `title` option, or suggested from the footage)
- chapter titles  where the scene changes (named from the picture: "the café", "the street"…)
- commentary      short remarks at the most expressive moments ("the view tho", "10/10")
- outro           a closing card and/or a fade to black at the end
- date stamp      camcorder-style date in a corner, from when each clip was filmed

Everything is a normal text item in the timeline, so it can be retyped, moved, restyled or
deleted in the editor. Font, colour, size, position, animation and timing copy the references.
"""

from __future__ import annotations

import re
import uuid
from collections import Counter
from datetime import datetime
from typing import Callable

import numpy as np

from . import db
from .options import RenderOptions

# scene names for chapter titles (CLIP zero-shot on the picture)
SCENES = ["the café", "coffee", "breakfast", "lunch", "dinner", "dessert", "the restaurant", "the market",
          "the street", "the city", "the view", "the beach", "the park", "the museum", "shopping", "the hotel",
          "home", "getting ready", "the train", "the airport", "the car", "night out", "the gym", "the office"]
COMMENTS = {
    "laughter": ["i can't", "crying", "not me", "the laugh"],
    "food": ["10/10", "so good", "obsessed", "worth it"],
    "shock": ["wait what", "no way", "omg"],
    "energy": ["vibes", "let's go", "core memory", "the best day"],
    "view": ["the view tho", "obsessed", "unreal"],
}
STOP = {"I", "I'm", "I'll", "I've", "I'd", "OK", "Okay", "Oh", "Yeah", "Yes", "No", "So", "And", "But", "The",
        "This", "That", "It", "We", "You", "My", "Hi", "Hey", "Wow", "Like", "Um", "Uh", "Mm", "Hmm"}


def _id() -> str:
    return f"t{uuid.uuid4().hex[:8]}"


def switches(profile, opts: RenderOptions) -> dict:
    from .elements import enabled

    on = enabled((profile.elements if profile else None) or {})
    for key, opt in (("intro", opts.intro_title), ("chapters", opts.chapter_titles),
                     ("commentary", opts.commentary_text), ("stamp", opts.date_stamp)):
        if opt is not None:
            on[key] = opt
    if opts.outro is not None:
        on["outro_text"] = on["fade_out"] = opts.outro
    return on


def _style(el: dict, role: str, opts: RenderOptions, *, default_font: str, default_anim: str,
           default_size: float) -> dict:
    st = el.get(role) or {}
    anim = opts.text_animation or st.get("anim_in") or default_anim
    return {"font": opts.text_font or st.get("font") or default_font, "color": st.get("color") or "#FFFFFF",
            "outline": "#101010", "size": float(np.clip(st.get("size") or default_size, 0.02, 0.16)),
            "bold": False, "box": False, "anim_in": anim, "anim_out": st.get("anim_out") or "fade"}


def suggest_title(clips: list[dict]) -> str:
    """A title from the footage: a place or name you mention (capitalised mid-sentence), else
    the month it was filmed + "vlog"."""
    from .corrections import effective_transcript

    names: Counter = Counter()
    first_date = None
    for c in clips:
        words = (effective_transcript(c["hash"]) or {}).get("words", [])
        prev = "."
        for w in words:
            raw = w.get("word", "").strip()
            w2 = re.sub(r"[^\w'’-]", "", raw)
            if len(w2) >= 3 and w2[0].isupper() and w2 not in STOP and not prev.endswith((".", "?", "!")):
                names[w2] += 1
            prev = raw or prev
        if first_date is None:
            first_date = _filmed(c["hash"])
    # a name you say at least twice (a one-off is too often a mis-heard word)
    if names and names.most_common(1)[0][1] >= 2:
        return f"{names.most_common(1)[0][0].lower()} diaries"
    when = first_date or datetime.now()
    return f"{when.strftime('%B').lower()} vlog"


def _filmed(file_hash: str) -> datetime | None:
    m = db.get_media(file_hash) or {}
    ct = (m.get("meta") or {}).get("creation_time")
    if not ct:
        return None
    try:
        return datetime.fromisoformat(ct.replace("Z", "+00:00"))
    except ValueError:
        try:
            return datetime.strptime(ct[:19], "%Y-%m-%dT%H:%M:%S")
        except ValueError:
            return None


def scene_label(file_hash: str, t0: float, t1: float) -> tuple[str, float]:
    """What the picture shows (from the cached 1 fps CLIP embeddings) and how sure (margin)."""
    from .visual import clip_embed_text, clip_embeddings

    emb = clip_embeddings(file_hash)
    if not len(emb):
        return "", 0.0
    a, b = int(max(0, t0)), int(min(len(emb), max(t0 + 1, t1)))
    v = emb[a:b].mean(axis=0)
    v = v / (np.linalg.norm(v) + 1e-9)
    T = _scene_text()
    sims = T @ v
    order = np.argsort(-sims)
    return SCENES[int(order[0])], float(sims[order[0]] - sims[order[1]])


_SCENE_T = None


def _scene_text() -> np.ndarray:
    global _SCENE_T
    if _SCENE_T is None:
        from .visual import clip_embed_text

        _SCENE_T = clip_embed_text([f"a vlog shot of {s}" for s in SCENES])
    return _SCENE_T


def text_items(doc: dict, profile, opts: RenderOptions, fa: Callable, clip_starts: dict, clip_len: Callable) -> list[dict]:
    """Intro/chapter/commentary/outro/stamp text items for a timeline document."""
    from .timeline import expressive_moments

    on = switches(profile, opts)
    el = (profile.elements if profile else None) or {}
    clips = doc["clips"]
    if not clips:
        return []
    items: list[dict] = []
    busy: list[tuple[float, float]] = []   # output-time spans already holding a title

    def free(a: float, b: float) -> bool:
        return all(b <= x - 0.3 or a >= y + 0.3 for x, y in busy)

    def add(clip: dict, offset: float, dur: float, text: str, kind: str, style: dict, x: float, y: float) -> None:
        cl = clip_len(clip)
        offset = float(np.clip(offset, 0.0, max(0.0, cl - 0.5)))
        dur = float(min(dur, cl - offset))
        if dur < 0.6:
            return
        t = clip_starts[clip["id"]] + offset
        busy.append((t, t + dur))
        items.append({"id": _id(), "clip": clip["id"], "offset": round(offset, 3), "dur": round(dur, 3), "text": text,
                      "x": round(float(np.clip(x, 0.05, 0.95)), 3), "y": round(float(np.clip(y, 0.05, 0.95)), 3),
                      "scale": 1.0, "rotation": 0.0, "kind": kind, "style": style, "auto": True, "edited": False})

    total = sum(clip_len(c) for c in clips)
    if on["intro"]:
        st = _style(el, "intro", opts, default_font="serif_italic", default_anim="fade", default_size=0.08)
        seconds = float(np.clip((el.get("intro") or {}).get("seconds", 3.0), 1.8, 5.0))
        ref = el.get("intro") or {}
        first = next((c for c in clips if not c.get("hook")), clips[0])   # after the hook, if any
        add(first, 0.3, seconds, opts.title or suggest_title(clips), "title", st, ref.get("x", 0.5), ref.get("y", 0.45))
    if on["outro_text"]:
        ref = el.get("outro") or {}
        st = _style(el, "outro", opts, default_font="serif_italic", default_anim="fade", default_size=0.06)
        seconds = float(np.clip(ref.get("seconds", 3.0), 1.8, 4.5))
        last = clips[-1]
        add(last, clip_len(last) - seconds, seconds, "thanks for watching", "outro", st, ref.get("x", 0.5), ref.get("y", 0.5))
    if on["chapters"] and len(clips) > 1:
        ref = el.get("chapter") or {}
        st = _style(el, "chapter", opts, default_font="script", default_anim="fade", default_size=0.07)
        n = max(1, int(round((ref.get("per_minute") or 1.0) * total / 60)))
        seconds = float(np.clip(ref.get("seconds", 2.5), 1.5, 4.0))
        cands, prev = [], None
        for i, c in enumerate(clips):
            label, sure = scene_label(c["hash"], c["start"], c["end"])
            new_file = prev is not None and c["hash"] != prev[1]
            if sure < (0.004 if new_file else 0.01):   # not sure what the place is: no chapter here
                prev = (prev[0] if prev else "", c["hash"], c["end"])
                continue
            new_place = prev is None or label != prev[0] or c["hash"] != prev[1] or abs(c["start"] - prev[2]) > 60
            if i > 0 and new_place and label:
                cands.append((sure + (0.5 if c["hash"] != prev[1] else 0.0), c, label))
            prev = (label, c["hash"], c["end"])
        used_labels: set[str] = set()
        for sure, c, label in sorted(cands, key=lambda x: -x[0]):
            if len([it for it in items if it["kind"] == "chapter"]) >= n:
                break
            t = clip_starts[c["id"]] + 0.2
            if label in used_labels or not free(t, t + seconds):
                continue
            used_labels.add(label)
            add(c, 0.2, seconds, label, "chapter", st, ref.get("x", 0.5), ref.get("y", 0.5))
    if on["commentary"]:
        ref = el.get("commentary") or {}
        st = _style(el, "commentary", opts, default_font="handwritten", default_anim="pop", default_size=0.055)
        n = max(1, int(round((ref.get("per_minute") or 1.0) * total / 60)))
        seconds = float(np.clip(ref.get("seconds", 2.2), 1.2, 3.5))
        used: Counter = Counter()
        k = 0
        for m in expressive_moments(doc, fa):
            if k >= n:
                break
            c = m["clip"]
            cl = clip_len(c)
            # at the moment, or a little before/after it if a title is there already
            for shift in (0.0, -1.5, 1.5, -3.0, 3.0):
                off = float(np.clip(m["t"] - c["start"] - 0.3 + shift, 0.0, max(0.0, cl - seconds)))
                t = clip_starts[c["id"]] + off
                if free(t, t + seconds):
                    break
            else:
                continue
            mood = m["mood"]
            if mood == "energy":
                label, sure = scene_label(c["hash"], c["start"], c["end"])
                if label in ("the view", "the city", "the beach", "the park") and sure > 0.01:
                    mood = "view"
            lines = COMMENTS[mood]
            text = lines[used[mood] % len(lines)]
            used[mood] += 1
            add(c, off, seconds, text, "commentary", st, ref.get("x", 0.3), ref.get("y", 0.3))
            k += 1
    if on["stamp"]:
        ref = el.get("stamp") or {}
        st = _style(el, "stamp", opts, default_font="pixel", default_anim="none", default_size=0.04)
        st.update(anim_in="none", anim_out="none", font=(el.get("stamp") or {}).get("font") or "pixel")
        for c in clips:
            when = _filmed(c["hash"])
            if when is None:
                continue
            text = when.strftime("%b %d %Y").upper()
            items.append({"id": _id(), "clip": c["id"], "offset": 0.0, "dur": round(clip_len(c), 3), "text": text,
                          "x": ref.get("x", 0.86), "y": ref.get("y", 0.9), "scale": 1.0, "rotation": 0.0,
                          "kind": "stamp", "style": st, "auto": True, "edited": False})
    return items


def fade_items(doc: dict, profile, opts: RenderOptions, clip_len: Callable) -> list[dict]:
    """Fade to black at the end (and from black at the start) when the references do."""
    on = switches(profile, opts)
    el = (profile.elements if profile else None) or {}
    out = []
    if not doc["clips"]:
        return out
    if on["fade_out"]:
        last = doc["clips"][-1]
        d = min(1.2, clip_len(last) * 0.5)
        out.append({"id": f"e{uuid.uuid4().hex[:8]}", "clip": last["id"], "kind": "fade_out",
                    "offset": round(clip_len(last) - d, 3), "dur": round(d, 3), "auto": True, "edited": False})
    if el.get("fade_in", 0) >= 0.5 and opts.outro is not False:
        first = doc["clips"][0]
        out.append({"id": f"e{uuid.uuid4().hex[:8]}", "clip": first["id"], "kind": "fade_in", "offset": 0.0,
                    "dur": round(min(0.8, clip_len(first) * 0.4), 3), "auto": True, "edited": False})
    return out
