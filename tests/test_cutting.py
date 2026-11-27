"""Cutting: detection of transitions / freeze / montage / speed in a synthetic reference (real footage
pieces), and rendering of speed, freeze, mute, transitions and B-roll overlays."""
import subprocess

import numpy as np
import pytest

from conftest import ROOT

FOOTAGE = ROOT / "test_footage" / "IMG_0875.MOV"


@pytest.mark.skipif(not FOOTAGE.exists(), reason="needs the test footage")
def test_detects_cutting_elements(tmp_home, tmp_path):
    import synth_cutting
    from autocut import music
    from autocut.cutting import _speed_kinds, enabled, measure_cutting, summarize
    from autocut.ingest import ingest_file

    ref = tmp_path / "cut.mp4"
    synth_cutting.make_reference(ref, FOOTAGE, music.ensure_builtin()["upbeat_bed_118"])
    m = measure_cutting(ingest_file(ref).hash)
    kinds = {round(t["t"]): t["kind"] for t in m["transitions"]}
    assert kinds.get(4) == "dip_black" and kinds.get(8) == "whip" and kinds.get(25) == "glitch", kinds
    assert len(m["freezes"]) == 1 and 15.5 < m["freezes"][0] < 16.6
    assert len(m["montages"]) == 1 and m["montages"][0]["shots"] >= 4
    assert _speed_kinds(m["motion"]) == (1, 1)            # the 4× speed-up and the slow-motion shot
    on = enabled(summarize([m]))
    assert on["freeze"] and on["transitions"] and on["montage"]
    assert not on["speedup"] and not on["hook"]           # one shot isn't a habit; no title → no hook


def _clip(tmp_path, name, seconds=6):
    p = tmp_path / name
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s=640x360:r=30:d={seconds}",
                    "-f", "lavfi", "-i", f"sine=f=440:sample_rate=48000:d={seconds}", "-c:v", "libx264",
                    "-c:a", "aac", str(p)], check=True)
    return p


def test_render_speed_freeze_mute_transitions_broll(tmp_home, tmp_path):
    from autocut.ffmpeg import load_audio
    from autocut.ingest import ingest_file
    from autocut.render import TimelineClip, render_timeline

    a = ingest_file(_clip(tmp_path, "a.mp4")).hash
    b = ingest_file(_clip(tmp_path, "b.mp4")).hash
    out = tmp_path / "o.mp4"
    clips = [TimelineClip(a, 0, 2, freeze=1.0), TimelineClip(a, 2, 6, speed=2.0, mute=True), TimelineClip(a, 0, 1, speed=0.5)]
    info = render_timeline(clips, out, preview=False, transitions=[{"t": 3.0, "kind": "dip_black", "dur": 0.4}],
                           videos=[{"hash": b, "src": 1.0, "t0": 5.0, "t1": 6.0, "mode": "pip", "x": 0.75, "y": 0.3, "w": 0.3}])
    assert info["frames"] == 30 * (3 + 2 + 2)
    dur = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)]))
    assert abs(dur - 7.0) < 0.05

    def frame(t):
        buf = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t}", "-i", str(out), "-frames:v", "1", "-vf", "scale=160:90",
                              "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True).stdout
        return np.frombuffer(buf, np.uint8).astype(int)

    assert np.abs(frame(2.2) - frame(2.8)).mean() < 2            # frozen
    assert frame(3.0).mean() < 25                                 # dipped to black at the cut
    y = load_audio(out, 16000)
    rms = lambda s, e: float(np.sqrt(np.mean(y[int(s * 16000):int(e * 16000)] ** 2)))  # noqa: E731
    assert rms(0.5, 1.5) > 10 * rms(3.3, 4.7)                     # the muted, sped-up part is silent
