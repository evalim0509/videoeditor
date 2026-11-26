"""Sound: pause/filler removal, music ducking under the voice, voice clean-up, music library."""
import subprocess

import numpy as np


def _w(word, a, b):
    return {"word": word, "start": a, "end": b}


def test_tighten_cuts_pauses_and_fillers_not_laughs():
    from autocut.tighten import tighten_clip

    words = [_w(" so", 1.0, 1.3), _w(" we", 1.35, 1.6), _w(" went", 3.0, 3.3),       # 1.4 s pause
             _w(" um", 3.5, 3.8), _w(" there", 4.0, 4.3), _w(" ha", 4.4, 4.6), _w(" yes", 6.0, 6.3)]
    clip = {"id": "c1", "hash": "h", "start": 0.8, "end": 6.6}
    pieces = tighten_clip(clip, words)
    spans = [(p["start"], p["end"]) for p in pieces]
    # every cut sits in a gap between words (never mid-word)
    for a, b in spans:
        for w in words:
            assert not (w["start"] < a < w["end"]) and not (w["start"] < b < w["end"])
    kept = lambda w: any(a <= w["start"] and w["end"] <= b for a, b in spans)  # noqa: E731
    assert not kept(words[3])                       # "um" is gone
    assert all(kept(w) for i, w in enumerate(words) if i != 3)
    assert len(pieces) == 4 and pieces[0]["id"] == "c1" and pieces[1]["id"] == "c1_1"
    # the pause before "yes" is kept when people are laughing in it
    lau = np.zeros(10)
    lau[5] = 0.8
    pieces2 = tighten_clip(clip, words, lau)
    assert len(pieces2) == 3


def _band_db(y, sr, lo, hi, a, b):
    seg = y[int(a * sr):int(b * sr)]
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
    f = np.fft.rfftfreq(len(seg), 1 / sr)
    return 20 * np.log10(spec[(f >= lo) & (f <= hi)].mean() + 1e-9)


def test_music_ducks_under_voice_and_voice_cleanup(tmp_home, tmp_path):
    from autocut import music
    from autocut.ffmpeg import load_audio
    from autocut.ingest import ingest_file
    from autocut.render import TimelineClip, render_timeline

    # "voice" = 1 kHz tone on 0-3 s and 6-9 s, silent between; light hiss throughout
    src = tmp_path / "talk.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=12",
                    "-f", "lavfi", "-i", "sine=f=1000:sample_rate=48000:d=12",
                    "-f", "lavfi", "-i", "anoisesrc=c=white:a=0.02:r=48000:d=12",
                    "-filter_complex", "[1:a]volume='if(lt(mod(t,6),3),0.5,0)':eval=frame[v];[v][2:a]amix=2:normalize=0[a]",
                    "-map", "0:v", "-map", "[a]", "-c:v", "libx264", "-c:a", "aac", "-b:a", "256k", str(src)], check=True)
    h = ingest_file(src).hash
    bed = music.ensure_builtin()["soft_bed_90"]
    out = tmp_path / "out.mp4"
    render_timeline([TimelineClip(h, 0, 12)], out, preview=False,
                    music=[{"path": bed, "t0": 0, "t1": 12, "seek": 0, "gain_db": -10, "duck": True}])
    y = load_audio(out, 16000)
    # the music's low end (kick/bass, where the "voice" has nothing) drops while the voice plays
    on = np.mean([_band_db(y, 16000, 40, 160, a, a + 2) for a in (0.5, 6.5)])
    off = np.mean([_band_db(y, 16000, 40, 160, a, a + 2) for a in (3.6, 9.6)])
    assert 6 < off - on < 20, (on, off)
    # clean-up lowers the hiss in the pauses
    out2 = tmp_path / "clean.mp4"
    render_timeline([TimelineClip(h, 0, 12)], out2, preview=False, voice_cleanup=True)
    out3 = tmp_path / "raw.mp4"
    render_timeline([TimelineClip(h, 0, 12)], out3, preview=False)
    rel = lambda p: _band_db(load_audio(p, 16000), 16000, 3000, 7000, 3.8, 5.6) - \
        _band_db(load_audio(p, 16000), 16000, 900, 1100, 0.5, 2.5)  # noqa: E731
    assert rel(out2) < rel(out3) - 3


def test_music_library_tempo(tmp_home):
    from autocut import music

    tracks = music.list_music()
    assert {t["id"] for t in tracks} >= {"builtin:soft_bed_90", "builtin:upbeat_bed_118"}
    assert abs(music.pick(120.0)["tempo"] - 118) < 3
    assert abs(music.pick(88.0)["tempo"] - 90) < 3
    assert abs(music.pick(180.0)["tempo"] - 90) < 3      # half time counts
