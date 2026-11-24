"""Vlog text & graphics: font matching, what each overlay is for, subtitle animations, and the full
detection on a synthetic reference (intro/chapters/commentary/outro/stamp + a bow sticker that gets
lifted out). The synthetic reference uses the real test footage as moving background."""
from pathlib import Path

import numpy as np
import pytest

from conftest import ROOT

FOOTAGE = ROOT / "test_footage" / "IMG_0875.MOV"


def _render(file: str, text: str, px: int) -> np.ndarray:
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    from autocut.config import ASSETS_DIR

    f = ImageFont.truetype(str(ASSETS_DIR / "fonts" / file), px)
    b = f.getbbox(text)
    tw, th = b[2] - b[0] + 16, b[3] - b[1] + 16
    rng = np.random.default_rng(5)
    bg = Image.fromarray(rng.integers(0, 255, (th // 6 + 2, tw // 6 + 2, 3), dtype=np.uint8)).resize((tw, th), Image.BICUBIC)
    ImageDraw.Draw(bg).text((8 - b[0], 8 - b[1]), text, font=f, fill=(255, 255, 255), stroke_width=2, stroke_fill=(20, 20, 20))
    return np.array(bg.filter(ImageFilter.GaussianBlur(0.5)))


@pytest.mark.parametrize("cls", ["sans", "serif_italic", "handwritten", "pixel"])
def test_font_classifier_on_unseen_words(cls):
    from autocut.elements import FONTS, _appearance

    hits = 0
    words = ["golden hour", "see you soon", "brunch time", "my morning"]
    for w in words:
        a = _render(FONTS[cls][1], w, 34)
        look = _appearance([a, a, a], (0, 0, a.shape[1], a.shape[0]))
        hits += look["font"] == cls
        assert look["contrast"] > 85 and look["color"].upper() >= "#E0E0E0"
    assert hits >= 3, hits


def test_roles():
    from autocut.elements import classify_roles, enabled, summarize

    def t(t0, t1, x, y, h, w=0.2, font="sans"):
        return {"t0": t0, "t1": t1, "x": x, "y": y, "w": w, "h": h, "font": font, "color": "#FFFFFF",
                "anim_in": "fade", "anim_out": "fade"}

    texts = [t(1, 3.5, 0.5, 0.45, 0.11, 0.35, "serif_italic"),                  # intro
             *[t(s, s + 4, 0.86, 0.9, 0.044, 0.15, "pixel") for s in (0.5, 6, 12, 20, 30)],  # stamp
             t(9.6, 11.4, 0.5, 0.5, 0.1, font="script"),                       # chapter
             t(16, 18, 0.3, 0.28, 0.06, font="handwritten"),                   # commentary
             t(25, 27, 0.7, 0.3, 0.06, font="handwritten"),                    # commentary
             t(36, 39, 0.5, 0.5, 0.09, 0.4, "serif_italic")]                   # outro
    r = classify_roles(texts, 40.0)
    assert r["intro"] == [0] and r["stamp"] == [1, 2, 3, 4, 5] and r["chapter"] == [6]
    assert r["commentary"] == [7, 8] and r["outro"] == [9]
    s = summarize([{"duration": 40.0, "texts": texts, "stickers": [], "fade_out": True, "fade_in": False}])
    assert s["chapter"]["font"] == "script" and s["stamp"]["font"] == "pixel"
    assert all(enabled(s)[k] for k in ("intro", "chapters", "commentary", "outro_text", "stamp", "fade_out"))
    assert not enabled({})["intro"]


def test_ass_fonts_and_animations(tmp_path):
    from autocut.timeline import write_ass

    doc = {"canvas": {"w": 1920, "h": 1080, "fps": 30.0}, "options": {},
           "clips": [{"id": "c1", "hash": "h", "start": 0.0, "end": 10.0}],
           "texts": [{"clip": "c1", "offset": o, "dur": 2.5, "text": txt, "x": 0.5, "y": 0.5, "scale": 1, "rotation": 0,
                      "kind": "title", "style": {"font": f, "anim_in": a, "anim_out": "fade", "size": 0.08}}
                     for o, txt, f, a in ((0, "fade me", "serif_italic", "fade"), (3, "pop", "script", "pop"),
                                          (6, "slide", "handwritten", "slide"), (8, "abc", "pixel", "typewriter"))]}
    n = write_ass(doc, tmp_path / "t.ass")
    ass = (tmp_path / "t.ass").read_text()
    assert "\\fnPlayfair Display" in ass and "\\i1" in ass and "\\fnDancing Script" in ass and "\\fnVT323" in ass
    assert "\\fad(300,250)" in ass and "\\fscx35" in ass and "\\move(" in ass
    assert n == 3 + 3  # three plain events + "abc" typed on letter by letter
    assert "a{\\alpha&HFF&}bc" in ass


@pytest.mark.skipif(not FOOTAGE.exists(), reason="needs the test footage as background")
def test_detects_vlog_elements_and_lifts_sticker(tmp_home, tmp_path):
    from PIL import Image

    from autocut.elements import classify_roles, enabled, measure_elements, summarize
    from autocut.ingest import ingest_file
    from autocut.library import resolve

    import synth_elements

    ref = tmp_path / "ref.mp4"
    synth_elements.make_reference(ref, FOOTAGE)
    m = measure_elements(ingest_file(ref).hash)
    roles = classify_roles(m["texts"], m["duration"])
    T = m["texts"]
    assert len(roles["intro"]) == 1 and T[roles["intro"][0]]["font"] == "serif_italic"
    assert T[roles["intro"][0]]["anim_in"] == "fade"
    assert sorted(T[i]["anim_in"] for i in roles["chapter"]) == ["pop", "slide"]
    assert all(T[i]["font"] == "script" for i in roles["chapter"])
    com = [T[i] for i in roles["commentary"]]
    assert len(com) == 1 and com[0]["font"] == "handwritten" and com[0]["anim_in"] == "typewriter"
    assert len(roles["outro"]) == 1 and m["fade_out"]
    assert len(roles["stamp"]) >= 3 and all(T[i]["font"] == "pixel" for i in roles["stamp"])
    r_, g_, b_ = (int(T[roles["stamp"][0]]["color"][k:k + 2], 16) for k in (1, 3, 5))
    assert r_ > 215 and 130 < g_ < 190 and b_ < 100   # orange
    # the bow is lifted out as one sticker, used twice
    assert len(m["stickers"]) == 1 and len(m["stickers"][0]["uses"]) >= 2
    png = Image.open(resolve(m["stickers"][0]["asset"], "stickers")).convert("RGBA")
    a = np.asarray(png)
    assert 0.4 < (a[..., 3] > 128).mean() < 0.95          # a cut-out, not a rectangle
    pink = a[a[..., 3] > 128][:, :3].astype(int)
    assert np.median(pink[:, 0]) > 200 and np.median(pink[:, 0] - pink[:, 1]) > 30
    assert all(enabled(summarize([m])).values())
