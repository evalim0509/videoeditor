"""The editable timeline (what the CapCut-style editor shows and the renderer renders).

{
  "version": 1,
  "canvas":  {"w": 1920, "h": 1080, "fps": 30.0},
  "options": {RenderOptions},
  "clips":   [{"id", "hash", "start", "end"}],                     # main track, in play order
  "texts":   [{"id", "clip", "src" | "offset", "dur", "text", "x", "y", "scale", "rotation",
               "kind": "caption"|"title", "style": {...}, "auto", "edited"}],
  "stickers":[{"id", "clip", "offset", "dur", "asset", "x", "y", "scale", "rotation", "auto", "edited"}],
  "sounds":  [{"id", "clip", "offset", "asset", "gain_db", "auto", "edited"}],
  "effects": [{"id", "clip", "offset", "dur", "kind": "zoom"|"flash"|"shake", "auto", "edited"}]
}

Anchoring keeps things where they belong when clips are reordered or trimmed:
- captions are anchored to the *source time* of the words (`src`), so they follow the speech;
- everything else is anchored to its clip (`offset` seconds from the clip's start).
An item outside its clip (after trimming) is simply not shown. Items you add or edit are marked
`edited`; regenerating the automatic ones (e.g. after the quick review screen) never touches them.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Callable

import numpy as np

from . import db
from .editspec import EditSpec
from .options import RenderOptions
from .style import ASPECTS, StyleProfile

VERSION = 1
TRACKS = ("texts", "stickers", "sounds", "effects", "videos")


def _id(prefix: str) -> str:
    return f"{prefix}{uuid.uuid4().hex[:8]}"


def clip_frames(c: dict, fps: float) -> int:
    """Output frames of a clip (same rounding as the renderer): speed changes and freeze frames
    change its length on the timeline."""
    sp = max(0.05, float(c.get("speed", 1.0) or 1.0))
    return max(1, int(round(((c["end"] - c["start"]) / sp + max(0.0, float(c.get("freeze", 0.0) or 0.0))) * fps)))


def clip_starts(doc: dict) -> dict[str, float]:
    """Output-timeline start of every clip (same frame rounding as the renderer)."""
    fps, t, out = doc["canvas"]["fps"], 0, {}
    for c in doc["clips"]:
        out[c["id"]] = t / fps
        t += clip_frames(c, fps)
    return out


def total_duration(doc: dict) -> float:
    fps = doc["canvas"]["fps"]
    return sum(clip_frames(c, fps) for c in doc["clips"]) / fps


def resolve_time(doc: dict, item: dict, starts: dict | None = None) -> tuple[float, float] | None:
    """(t0, t1) on the output timeline, or None if the item isn't visible (its clip is gone or it
    falls outside the clip after trimming)."""
    starts = starts or clip_starts(doc)
    clip = next((c for c in doc["clips"] if c["id"] == item.get("clip")), None)
    if clip is None:
        return None
    cdur = clip_frames(clip, doc["canvas"]["fps"]) / doc["canvas"]["fps"]
    off = ((item["src"] - clip["start"]) / max(0.05, float(clip.get("speed", 1.0) or 1.0))) if "src" in item \
        else item.get("offset", 0.0)
    dur = item.get("dur", 0.0)
    if off >= cdur - 0.02 or off + max(dur, 0.01) <= 0:
        return None
    a = max(0.0, off)
    b = min(cdur, off + dur) if dur else a
    return starts[clip["id"]] + a, starts[clip["id"]] + b


# ------------------------------------------------------------------ build from an auto-edit

def _canvas(selection: dict, opts: RenderOptions) -> dict:
    from .stylematch import output_size

    first = db.get_media(selection["clips"][0]["hash"])["meta"]
    sw, sh = first["display_width"], first["display_height"]
    aspect = opts.aspect if opts.aspect in ASPECTS else None
    w, h = output_size(aspect, sw, sh) if aspect else (sw - sw % 2, sh - sh % 2)
    return {"w": w, "h": h, "fps": float(first.get("fps") or 30.0)}


def _effect_switches(profile: StyleProfile | None, opts: RenderOptions) -> dict:
    from .effects import enabled

    on = enabled(profile.effects if profile else None)
    for key, opt in (("sfx", opts.sound_effects), ("stickers", opts.stickers), ("flash", opts.flash),
                     ("shake", opts.shake)):
        if opt is not None:
            on[key] = opt
    return on


def caption_items(doc: dict, selection: dict, profile: StyleProfile | None, opts: RenderOptions) -> list[dict]:
    """Caption lines (your voice only, chunked like before) as positioned text items."""
    import tempfile

    from .stylematch import Segment, build_captions

    fps = doc["canvas"]["fps"]
    W, H = doc["canvas"]["w"], doc["canvas"]["h"]
    segs = [Segment(c["hash"], c["start"], c["end"], i) for i, c in enumerate(doc["clips"])]
    lines: list[tuple[float, float, str]] = []
    with tempfile.TemporaryDirectory() as d:
        build_captions(segs, fps, (W, H), profile, Path(d) / "c.ass", options=opts, collect=lines)
    starts = clip_starts(doc)
    pos = opts.caption_position
    if pos == "auto":
        pos = profile.caption_position if (profile and profile.caption_position not in (None, "none")) else "bottom"
    y = {"top": 0.1, "middle": 0.5}.get(pos, 0.76 if H > W else 0.9)
    rel = profile.caption_height if (profile and profile.caption_height) else 0.045
    size = float(np.clip(rel * 1.05, 0.032 if H > W else 0.028, 0.06))
    cap = ((profile.elements if profile else None) or {}).get("caption") or {}
    cap_anim = cap.get("anim_in") if cap.get("anim_in") in ("fade", "pop") else "none"
    items = []
    for a, b, text in lines:
        # which clip is this line in? anchor it to the source time of its first word
        clip = next((c for c in doc["clips"] if starts[c["id"]] - 1e-3 <= a < starts[c["id"]] + clip_frames(c, fps) / fps), None)
        if not clip:
            continue
        src = clip["start"] + (a - starts[clip["id"]])
        items.append({"id": _id("t"), "clip": clip["id"], "src": round(src, 3), "dur": round(b - a, 3),
                      "text": text, "x": 0.5, "y": y, "scale": 1.0, "rotation": 0.0, "kind": "caption",
                      "style": {"size": round(size * opts.caption_scale, 4), "color": "#FFFFFF",
                                "outline": "#101010", "bold": False, "box": False,
                                "karaoke": opts.caption_style == "karaoke", "anim_in": cap_anim,
                                "anim_out": "none"},
                      "auto": True, "edited": False})
    return items


def expressive_moments(doc: dict, fa: Callable) -> list[dict]:
    """The most expressive second of every clip (laughter / energy), with a mood guess
    (laughter | shock | food | energy), best first."""
    moments = []
    for c in doc["clips"]:
        f = fa(c["hash"])
        a, b = int(c["start"]), max(int(c["start"]) + 1, int(np.ceil(c["end"])))
        lau = f.scores["laughter"][a:b]
        en = f.scores["energy"][a:b]
        if not len(en):
            continue
        score = 1.5 * lau / max(0.02, float(f.scores["laughter"].max())) + en
        i = int(np.argmax(score))
        t = a + i + 0.5
        words = [w["word"].lower() for w in f.words if c["start"] <= w["start"] < c["end"]]
        text = "".join(words)
        mood = ("laughter" if lau[i] >= 0.5 * float(f.scores["laughter"].max()) and lau[i] > 0.02 else
                "shock" if any(k in text for k in ("oh my", "wow", "what", "omg")) else
                "food" if any(k in text for k in ("eat", "food", "dumpling", "noodle", "sauce", "oil", "lunch", "yum")) else
                "energy")
        face = f.face_area[min(len(f.face_area) - 1, int(t))] if len(f.face_area) else 0
        moments.append({"clip": c, "t": min(max(t, c["start"]), c["end"] - 0.3), "score": float(score[i]),
                        "mood": mood, "face": float(face)})
    moments.sort(key=lambda m: -m["score"])
    return moments


def effect_items(doc: dict, selection: dict, profile: StyleProfile | None, opts: RenderOptions) -> dict:
    """Automatic zoom cuts, sound effects, stickers, flashes and shakes, matched to the references."""
    from .library import pick_sfx, pick_sticker
    from .stylematch import plan_punch_ins, target_segment_length
    from .select import FileAnalysis

    out = {"stickers": [], "sounds": [], "effects": []}
    fps = doc["canvas"]["fps"]
    clips = doc["clips"]
    on = _effect_switches(profile, opts)
    fx = (profile.effects if profile else None) or {}
    dur = total_duration(doc)
    fas: dict[str, FileAnalysis] = {}

    def fa(h: str) -> FileAnalysis:
        if h not in fas:
            fas[h] = FileAnalysis(h)
        return fas[h]

    # zoom cuts (punch-ins) at word gaps
    want_zoom = opts.punch_ins if opts.punch_ins is not None else (profile is None or on.get("zoom", False))
    seg_len = target_segment_length(profile, opts.punch_in_spacing) if want_zoom else None
    if seg_len:
        for c in clips:
            if c.get("mute") or c.get("hook"):
                continue
            pts = plan_punch_ins(fa(c["hash"]), c["start"], c["end"], seg_len)
            bounds = [c["start"]] + pts + [c["end"]]
            for k in range(1, len(bounds) - 1, 2):
                out["effects"].append({"id": _id("e"), "clip": c["id"], "kind": "zoom",
                                       "offset": round(bounds[k] - c["start"], 3),
                                       "dur": round(bounds[k + 1] - bounds[k], 3), "scale": 1.15,
                                       "auto": True, "edited": False})
    starts = clip_starts(doc)
    cut_after = [c for c in clips[:-1]]  # a sound / flash goes on the cut at the end of these
    # sound effects: on cuts (most common), kinds in the reference's proportions
    if on["sfx"] and len(clips) > 1:
        kinds = fx.get("sfx_kinds") or {"whoosh": 1}
        order = [k for k, _ in sorted(kinds.items(), key=lambda kv: -kv[1])]
        rate = fx.get("sfx_per_minute") or 12.0
        n = max(1, min(len(cut_after), int(round(rate * dur / 60))))
        step = len(cut_after) / n
        for k in range(n):
            c = cut_after[int(k * step)]
            kind = order[k % len(order)] if order else "whoosh"
            kind = {"generic": "whoosh", "shutter": "shutter"}.get(kind, kind)
            cdur = clip_frames(c, fps) / fps
            out["sounds"].append({"id": _id("s"), "clip": c["id"], "offset": round(max(0.0, cdur - 0.3), 3),
                                  "asset": pick_sfx(kind), "gain_db": -6.0, "auto": True, "edited": False})
    # flashes on cuts
    if on["flash"] and len(clips) > 1:
        rate = fx.get("flash_rate") or 0.3
        every = max(1, int(round(1 / max(0.05, rate))))
        for k, c in enumerate(cut_after):
            if k % every == 0:
                cdur = clip_frames(c, fps) / fps
                out["effects"].append({"id": _id("e"), "clip": c["id"], "kind": "flash",
                                       "offset": round(max(0.0, cdur - 0.05), 3), "dur": 0.12,
                                       "auto": True, "edited": False})
    # the references' own stickers (lifted out of them), placed where the references put them
    el = (profile.elements if profile else None) or {}
    learned = []
    if opts.learned_stickers is not False and opts.stickers is not False:
        from .elements import enabled as el_enabled
        from .library import resolve

        if opts.learned_stickers or el_enabled(el)["learned_stickers"]:
            for st in el.get("stickers", []):
                try:
                    resolve(st["asset"], "stickers")
                    learned.append(st)
                except FileNotFoundError:
                    pass
    if learned:
        on["stickers"] = True
    # stickers / shakes at the most expressive moments
    if on["stickers"] or on["shake"]:
        moments = expressive_moments(doc, fa)
        if on["stickers"]:
            rate = max(fx.get("stickers_per_minute") or 0, el.get("stickers_per_minute") or 0) or 3.0
            n = max(1, min(len(moments), int(round(rate * dur / 60))))
            size = float(np.clip(fx.get("sticker_size", 0.12) or 0.12, 0.06, 0.25))
            # learned stickers in proportion to how often the references use each one
            pool = [st for st in learned for _ in range(max(1, int(st.get("uses", 1))))]
            for k, m in enumerate(moments[:n]):
                c = m["clip"]
                item = {"id": _id("k"), "clip": c["id"], "offset": round(max(0.0, m["t"] - c["start"] - 0.2), 3),
                        "dur": round(float(fx.get("sticker_seconds", 1.5) or 1.5), 2), "scale": 1.0,
                        "auto": True, "edited": False}
                if pool:
                    st = pool[k % len(pool)]
                    places = st.get("places") or [[st.get("x", 0.8), st.get("y", 0.25), st.get("size", 0.12)]]
                    px, py, ps = places[k % len(places)]
                    item.update(asset=st["asset"], x=px, y=py, w=float(np.clip(ps, 0.05, 0.4)), rotation=0.0,
                                dur=round(float(st.get("seconds", 1.5)), 2))
                else:
                    item.update(asset=pick_sticker(m["mood"], k), x=0.8 if k % 2 == 0 else 0.2, y=0.3, w=size,
                                rotation=-8.0 if k % 2 else 8.0)  # beside the face, alternating sides
                out["stickers"].append(item)
        if on["shake"]:
            rate = fx.get("shakes_per_minute") or 2.0
            for m in moments[:max(1, int(round(rate * dur / 60)))]:
                c = m["clip"]
                out["effects"].append({"id": _id("e"), "clip": c["id"], "kind": "shake",
                                       "offset": round(max(0.0, m["t"] - c["start"] - 0.2), 3), "dur": 0.4,
                                       "auto": True, "edited": False})
    return out


def picture_look(profile: StyleProfile | None, opts: RenderOptions) -> dict:
    """Bars / border / vignette / grain like the references, with your switches on top."""
    from .look import default_look

    lk = default_look(profile.look if profile else None)
    for key, opt, on_value in (("bars", opts.look_bars, True), ("vignette", opts.look_vignette, 0.6),
                               ("grain", opts.look_grain, 0.5), ("glow", opts.look_glow, 0.5),
                               ("leaks", opts.look_leaks, True)):
        if opt is not None:
            lk[key] = (lk[key] or on_value) if opt else (False if key in ("bars", "leaks") else 0.0)
    if opts.look_border is not None:
        lk["border"] = (lk["border"] or {"color": "#FFFFFF", "size": 0.03}) if opts.look_border else None
    lk["edited"] = False
    return lk


def music_items(doc: dict, profile: StyleProfile | None, opts: RenderOptions) -> list[dict]:
    """Background music under the whole edit when the references have music (or you ask for it),
    tempo-matched to the references; ducked under your voice."""
    from . import music

    want = opts.music if opts.music is not None else (bool(profile and profile.music_share >= 0.3)
                                                      or any(c.get("montage") for c in doc["clips"]))
    if not want:
        return []
    try:
        if opts.music_track:
            info = {**music.analyse(music.resolve(opts.music_track)), "id": opts.music_track}
        else:
            info = music.pick(profile.tempo if profile else None)
    except Exception as e:  # no usable track: the edit still renders, without music
        print(f"[autocut] music skipped: {e}")
        return []
    if not info:
        return []
    return [{"id": _id("m"), "asset": info["id"], "t0": 0.0, "t1": round(total_duration(doc), 3),
             "seek": info.get("first_beat", 0.0), "gain_db": opts.music_volume, "duck": opts.music_duck,
             "tempo": info.get("tempo"), "auto": True, "edited": False}]


def build_document(selection: dict, spec: EditSpec | None = None, profile: StyleProfile | None = None,
                   options: RenderOptions | None = None, keep: dict | None = None) -> dict:
    """Timeline for an auto-edit. `keep`: an existing document whose items you added/edited are kept."""
    spec = spec or EditSpec(**selection.get("spec", {}))
    opts = options or (RenderOptions(**selection["options"]) if selection.get("options") else RenderOptions.from_spec(spec))
    doc = {"version": VERSION, "options": opts.model_dump(), "style": profile.name if profile else None,
           "clips": [{"id": c.get("id") or _id("c"), "hash": c["hash"], "start": round(c["start"], 3),
                      "end": round(c["end"], 3), "text": c.get("text", ""), "reason": c.get("reason", "")}
                     for c in selection["clips"]],
           "texts": [], "stickers": [], "sounds": [], "effects": [], "music": [], "videos": []}
    for src, dst in zip(selection["clips"], doc["clips"]):
        for k in ("speed", "freeze", "mute", "transition", "montage"):
            if k in src:
                dst[k] = src[k]
    from .select import FileAnalysis

    fas: dict = {}

    def fa(h: str):
        if h not in fas:
            fas[h] = FileAnalysis(h)
        return fas[h]

    if opts.remove_pauses:   # cut "um"s and long pauses out of speech (never mid-word)
        from .tighten import tighten

        doc["clips"] = tighten(doc["clips"], max_pause=opts.max_pause)
    if not keep:             # hook / montage / freeze / transitions / B-roll like the references
        from .cutplan import plan

        plan(doc, profile, opts, fa, target=spec.target_duration)
    doc["canvas"] = _canvas(selection, opts)
    captions = opts.captions if opts.captions is not None else bool(profile and profile.captions_present)
    if captions:
        doc["texts"] = caption_items(doc, selection, profile, opts)
    for k, v in effect_items(doc, selection, profile, opts).items():
        doc[k] = v
    # vlog text elements (intro / chapters / commentary / outro / date stamp) and fades
    from . import titles

    fps = doc["canvas"]["fps"]
    clip_len = lambda c: clip_frames(c, fps) / fps  # noqa: E731
    doc["texts"] += titles.text_items(doc, profile, opts, fa, clip_starts(doc), clip_len)
    doc["effects"] += titles.fade_items(doc, profile, opts, clip_len)
    doc["music"] = music_items(doc, profile, opts)
    from .cover import choose

    doc["cover"] = choose(doc)
    doc["look"] = picture_look(profile, opts)
    if keep:
        if (keep.get("cover") or {}).get("edited"):
            doc["cover"] = keep["cover"]
        if (keep.get("look") or {}).get("edited"):
            doc["look"] = keep["look"]
        if any(m.get("edited") or not m.get("auto") for m in keep.get("music", [])):
            doc["music"] = keep["music"]
        ids = {c["id"] for c in doc["clips"]}
        for tr in TRACKS:
            mine = [it for it in keep.get(tr, []) if (it.get("edited") or not it.get("auto")) and it.get("clip") in ids]
            gone = {it["id"] for it in mine}
            doc[tr] = [it for it in doc[tr] if it["id"] not in gone] + mine
    return doc


# ------------------------------------------------------------------ validate edits from the app

def normalize(doc: dict) -> dict:
    """Make an edited document safe to render: known fields, clip edges in word gaps (never
    mid-word), sane ranges."""
    from .corrections import effective_transcript
    from .select import FileAnalysis

    opts = RenderOptions(**doc.get("options", {}))
    doc["options"] = opts.model_dump()
    clips = []
    for c in doc.get("clips", []):
        m = db.get_media(c["hash"])
        if not m:
            continue
        fa = FileAnalysis.__new__(FileAnalysis)
        fa.words = (effective_transcript(c["hash"]) or {"words": []})["words"]
        fa.duration = float(m["meta"]["duration"])
        s, e = max(0.0, float(c["start"])), min(fa.duration, float(c["end"]))
        if not c.get("mute"):   # muted shots have no speech to protect
            if not fa.is_safe(s):
                s = fa.safe_before(s, 0.0)
            if not fa.is_safe(e):
                e = fa.safe_after(e, fa.duration)
        if e - s < 0.3:
            continue
        cl = {**c, "id": c.get("id") or _id("c"), "start": round(s, 3), "end": round(e, 3)}
        if "speed" in cl:
            cl["speed"] = float(np.clip(float(cl["speed"] or 1.0), 0.1, 8.0))
        if "freeze" in cl:
            cl["freeze"] = float(np.clip(float(cl["freeze"] or 0.0), 0.0, 5.0))
        clips.append(cl)
    doc["clips"] = clips
    if clips:  # the shape may have changed in the editor's settings
        doc["canvas"] = _canvas({"clips": clips}, opts)
    ids = {c["id"] for c in clips}
    T = total_duration(doc) if clips else 0.0
    mus = []
    for m in doc.get("music", []) or []:
        m.setdefault("id", _id("m"))
        m["t0"] = float(np.clip(float(m.get("t0", 0.0)), 0.0, max(0.0, T - 0.5)))
        m["t1"] = float(np.clip(float(m.get("t1", T)), m["t0"] + 0.5, max(m["t0"] + 0.5, T)))
        m["gain_db"] = float(np.clip(float(m.get("gain_db", -16.0)), -40.0, 0.0))
        mus.append(m)
    doc["music"] = mus
    if doc.get("cover") and doc["cover"].get("clip") not in ids:
        doc["cover"] = None
    for tr in TRACKS:
        items = []
        for it in doc.get(tr, []):
            if it.get("clip") not in ids:
                continue
            it.setdefault("id", _id(tr[0]))
            for k in ("x", "y"):
                if k in it:
                    it[k] = float(np.clip(float(it[k]), -0.2, 1.2))
            if "dur" in it:
                it["dur"] = float(np.clip(float(it["dur"]), 0.05, 600))
            if "scale" in it:
                it["scale"] = float(np.clip(float(it["scale"]), 0.2, 6))
            items.append(it)
        doc[tr] = items
    return doc


# ------------------------------------------------------------------ render

def _ass_color(hexstr: str, alpha: int = 0) -> str:
    h = (hexstr or "#FFFFFF").lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def _anim_tags(anim_in: str, anim_out: str, x: float, y: float, W: int, dur_ms: int) -> tuple[str, str]:
    """(position tags, animation tags) for a text item."""
    pos = f"\\pos({x:.0f},{y:.0f})"
    tags = ""
    fin = 300 if anim_in == "fade" else 120 if anim_in in ("slide", "pop") else 0
    fout = 250 if anim_out == "fade" else 0
    if fin or fout:
        tags += f"\\fad({min(fin, dur_ms // 3)},{min(fout, dur_ms // 3)})"
    if anim_in == "slide":
        pos = f"\\move({x - 0.12 * W:.0f},{y:.0f},{x:.0f},{y:.0f},0,380)"
    elif anim_in == "pop":
        tags += "\\fscx35\\fscy35\\t(0,160,\\fscx112\\fscy112)\\t(160,260,\\fscx100\\fscy100)"
    return pos, tags


def write_ass(doc: dict, path: Path) -> int:
    from .elements import FONTS
    from .stylematch import _ass_time

    W, H = doc["canvas"]["w"], doc["canvas"]["h"]
    starts = clip_starts(doc)
    case = doc.get("options", {}).get("caption_case", "original")
    events = []
    for it in doc["texts"]:
        span = resolve_time(doc, it, starts)
        if not span or span[1] - span[0] < 0.05:
            continue
        st = it.get("style", {})
        size = max(8, int(round(st.get("size", 0.045) * H * it.get("scale", 1.0))))
        text = it["text"]
        if it.get("kind") == "caption":
            text = text.lower() if case == "lower" else text.upper() if case == "upper" else text
        text = text.replace("{", "(").replace("}", ")")
        family, _, italic = FONTS.get(st.get("font") or "sans", FONTS["sans"])
        dur_ms = int((span[1] - span[0]) * 1000)
        anim_in, anim_out = st.get("anim_in", "none"), st.get("anim_out", "none")
        pos, anim = _anim_tags(anim_in, anim_out, it["x"] * W, it["y"] * H, W, dur_ms)
        tags = (f"\\an5{pos}\\fn{family}\\fs{size}"
                f"\\1c{_ass_color(st.get('color', '#FFFFFF'))}\\3c{_ass_color(st.get('outline', '#101010'))}"
                f"\\bord{max(1, size // 14)}\\shad1" + ("\\b1" if st.get("bold") else "") +
                ("\\i1" if italic or st.get("italic") else ""))
        if abs(it.get("rotation", 0)) > 0.1:
            tags += f"\\frz{-it['rotation']:.1f}"
        if st.get("box"):
            tags += f"\\3c{_ass_color(st.get('box_color', '#000000'), 0x40)}\\bord{max(4, size // 4)}"
        if anim_in == "typewriter" and len(text) > 1:
            # letters appear one by one; the hidden rest keeps the line's layout fixed
            n = len(text)
            typing = min(1.2, 0.06 * n, (span[1] - span[0]) * 0.5)
            fade_out = "\\fad(0,250)" if anim_out == "fade" else ""
            for k in range(1, n + 1):
                a = span[0] + typing * (k - 1) / n
                b = span[0] + typing * k / n if k < n else span[1]
                shown = text[:k].replace("\n", "\\N")
                rest = text[k:].replace("\n", "\\N")
                body = shown + (f"{{\\alpha&HFF&}}{rest}" if rest else "")
                events.append(f"Dialogue: 0,{_ass_time(a)},{_ass_time(b)},Caption,,0,0,0,,{{{tags}{fade_out if k == n else ''}}}{body}")
            continue
        text = text.replace("\n", "\\N")
        events.append(f"Dialogue: 0,{_ass_time(span[0])},{_ass_time(span[1])},Caption,,0,0,0,,{{{tags}{anim}}}{text}")
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,Inter SemiBold,48,&H00FFFFFF,&H70FFFFFF,&H00101010,&H80000000,0,0,0,0,100,100,0,0,1,3,1,5,{int(W * 0.06)},{int(W * 0.06)},20,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return len(events)


def render_extras(doc: dict, starts: dict, W: int, H: int) -> dict:
    """Transitions at cuts, video overlays (B-roll / picture-in-picture) and the picture look."""
    trans = [{"t": starts[c["id"]], **c["transition"]} for i, c in enumerate(doc["clips"])
             if i > 0 and isinstance(c.get("transition"), dict) and c["transition"].get("kind")]
    videos = []
    for v in doc.get("videos", []):
        span = resolve_time(doc, v, starts)
        if span and span[1] - span[0] > 0.1 and db.get_media(v["hash"]):
            videos.append({"hash": v["hash"], "src": float(v.get("from", 0.0)), "t0": span[0], "t1": span[1],
                           "mode": v.get("mode", "full"), "x": v.get("x", 0.75), "y": v.get("y", 0.3),
                           "w": v.get("w", 0.33)})
    from .look import filters as look_filters

    look = look_filters(doc.get("look"), W, H)
    return {"transitions": trans, "videos": videos, "look": look}


def render_document(doc: dict, out: Path, *, profile: StyleProfile | None = None, preview: bool = True,
                    progress: Callable[[str, float], None] | None = None) -> dict:
    import shutil

    from .config import ASSETS_DIR, get_settings
    from .library import resolve
    from .render import TimelineClip, render_timeline
    from .stylematch import (Segment, _ffpath, crop_filter, crop_filter_centered, footage_lab_stats,
                             make_color_lut)

    doc = normalize(doc)
    if not doc["clips"]:
        raise ValueError("The timeline has no clips.")
    opts = RenderOptions(**doc["options"])
    W, H, fps = doc["canvas"]["w"], doc["canvas"]["h"], doc["canvas"]["fps"]
    starts = clip_starts(doc)
    work = get_settings().home / "renders" / f"doc_{uuid.uuid4().hex[:10]}"
    work.mkdir(parents=True, exist_ok=True)
    try:
        luts: dict[str, Path] = {}
        from .cutplan import distinct_look

        color = opts.color_match if opts.color_match is not None else distinct_look(profile)
        if color and profile and profile.lab_mean:
            for h in {c["hash"] for c in doc["clips"]}:
                sm, ss = footage_lab_stats(h, [(c["start"], c["end"]) for c in doc["clips"] if c["hash"] == h])
                luts[h] = make_color_lut(sm, ss, profile.lab_mean, profile.lab_std, work / f"{h[:10]}.cube")
        tclips: list[TimelineClip] = []
        for c in doc["clips"]:
            meta = db.get_media(c["hash"])["meta"]
            src_aspect = meta["display_width"] / meta["display_height"]
            target = W / H
            # split the clip where zoom cuts start/stop and where shakes happen
            zooms = [e for e in doc["effects"] if e["clip"] == c["id"] and e["kind"] == "zoom"]
            shakes = [e for e in doc["effects"] if e["clip"] == c["id"] and e["kind"] == "shake"]
            cuts = {c["start"], c["end"]}
            sp = max(0.05, float(c.get("speed", 1.0) or 1.0))
            for e in zooms + shakes:   # effect offsets are output time; the clip may be sped up
                for t in (c["start"] + e["offset"] * sp, c["start"] + (e["offset"] + e["dur"]) * sp):
                    if c["start"] + 0.1 < t < c["end"] - 0.1:
                        cuts.add(round(round(t * fps) / fps, 4))
            bounds = sorted(cuts)
            for k in range(len(bounds) - 1):
                a, b = bounds[k], bounds[k + 1]
                mid = ((a + b) / 2 - c["start"]) / sp
                zoom = next((e.get("scale", 1.15) for e in zooms if e["offset"] <= mid < e["offset"] + e["dur"]), 1.0)
                shake = any(e["offset"] <= mid < e["offset"] + e["dur"] for e in shakes)
                seg = Segment(c["hash"], a, b, 0, zoom=zoom)
                vf = []
                if abs(target - src_aspect) > 0.01 or zoom > 1.0:
                    cf = crop_filter(meta, seg, target) if opts.face_follow else crop_filter_centered(meta, seg, target)
                    if cf:
                        vf.append(cf)
                if shake:
                    vf.append("crop=iw*0.94:ih*0.94:'(iw-ow)/2+(iw-ow)/2*sin(t*47)':'(ih-oh)/2+(ih-oh)/2*cos(t*39)'")
                if c["hash"] in luts:
                    vf.append(f"lut3d=file='{_ffpath(luts[c['hash']])}':interp=tetrahedral")
                last = k == len(bounds) - 2
                tclips.append(TimelineClip(c["hash"], a, b, video_filters=vf,
                                           xfade_room=0.0 if not last else None, speed=sp,
                                           freeze=float(c.get("freeze", 0.0) or 0.0) if last else 0.0,
                                           mute=bool(c.get("mute"))))
        subs = work / "texts.ass"
        n_text = write_ass(doc, subs)
        overlays = []
        for it in doc["stickers"]:
            span = resolve_time(doc, it, starts)
            if span:
                overlays.append({"path": resolve(it["asset"], "stickers"), "t0": span[0], "t1": span[1],
                                 "x": it["x"], "y": it["y"], "w": it.get("w", 0.12) * it.get("scale", 1.0),
                                 "rotation": it.get("rotation", 0)})
        sfx = []
        for it in doc["sounds"]:
            span = resolve_time(doc, {**it, "dur": 0.01}, starts)
            if span:
                sfx.append({"path": resolve(it["asset"], "sfx"), "t": span[0], "gain_db": it.get("gain_db", -6.0)})
        flashes, fades = [], []
        for it in doc["effects"]:
            if it["kind"] in ("flash", "fade_out", "fade_in"):
                span = resolve_time(doc, it, starts)
                if not span:
                    continue
                if it["kind"] == "flash":
                    flashes.append(span)
                else:
                    fades.append({"t0": span[0], "t1": span[1], "kind": it["kind"][5:], "color": it.get("color", "black")})
        from . import music as music_lib

        tracks = []
        for m in doc.get("music", []):
            try:
                tracks.append({"path": music_lib.resolve(m["asset"]), "t0": m["t0"], "t1": m["t1"],
                               "seek": m.get("seek", 0.0), "gain_db": m.get("gain_db", -16.0),
                               "duck": m.get("duck", True)})
            except FileNotFoundError:
                pass
        extra = render_extras(doc, starts, W, H)
        info = render_timeline(tclips, out, fps=fps, size=(W, H), subtitles=subs if n_text else None,
                               music=tracks, voice_cleanup=opts.voice_cleanup, **extra,
                               preview=preview, fontsdir=ASSETS_DIR / "fonts", loudness=opts.loudness_lufs,
                               overlays=overlays, sfx=sfx, flashes=flashes, fades=fades, progress=progress)
        from .cover import render as render_cover

        try:
            cov = render_cover(doc, Path(out).with_name(Path(out).stem + ".cover.jpg"))
            info["cover"] = str(cov) if cov else None
        except Exception as e:  # a cover problem never fails the render
            print(f"[autocut] cover skipped: {e}")
        info.update({"music": len(tracks), "texts": n_text, "stickers": len(overlays), "sounds": len(sfx), "flashes": len(flashes),
                     "zooms": sum(1 for e in doc["effects"] if e["kind"] == "zoom"),
                     "shakes": sum(1 for e in doc["effects"] if e["kind"] == "shake")})
        return info
    finally:
        shutil.rmtree(work, ignore_errors=True)


def load(path: Path) -> dict:
    return json.loads(Path(path).read_text())


def save(path: Path, doc: dict) -> None:
    Path(path).write_text(json.dumps(doc, indent=1))
