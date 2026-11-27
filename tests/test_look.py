"""Picture look: bars / border / vignette / grain found in references made with those effects (real
footage underneath), not in clean footage; the look filters render."""
import subprocess

import pytest

from conftest import ROOT

FOOTAGE = ROOT / "test_footage" / "IMG_0875.MOV"


def _make(out, vf, ss=20, t=14):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(ss), "-t", str(t), "-i", str(FOOTAGE), "-vf", vf,
                    "-c:v", "libx264", "-crf", "20", "-an", str(out)], check=True)


@pytest.mark.skipif(not FOOTAGE.exists(), reason="needs the test footage")
def test_look_detection(tmp_home, tmp_path):
    from autocut.ingest import ingest_file
    from autocut.look import default_look, measure_look, summarize

    a, b, clean = tmp_path / "a.mp4", tmp_path / "b.mp4", tmp_path / "clean.mp4"
    _make(a, "scale=1280:720,noise=alls=22:allf=t+u,vignette=angle=PI/4,"
             "drawbox=x=0:y=0:w=iw:h=88:color=black:t=fill,drawbox=x=0:y=ih-88:w=iw:h=88:color=black:t=fill")
    _make(b, "scale=1216:684,pad=1280:720:32:18:color=0xF4EFE6", ss=60)
    _make(clean, "scale=1280:720", ss=90)
    la = default_look(summarize([measure_look(ingest_file(a).hash)]))
    lb = default_look(summarize([measure_look(ingest_file(b).hash)]))
    lc = default_look(summarize([measure_look(ingest_file(clean).hash)]))
    assert la["bars"] and la["vignette"] > 0 and la["grain"] > 0 and not la["border"]
    assert lb["border"] and lb["border"]["color"].startswith("#F") and not lb["bars"] and not lb["vignette"]
    assert not any(v for k, v in lc.items())


def test_look_filters_render(tmp_path):
    from autocut.look import filters

    vf = ",".join(filters({"bars": True, "border": {"color": "#FFFFFF", "size": 0.03}, "vignette": 0.6,
                           "grain": 0.5, "glow": 0.5, "leaks": True}, 640, 360))
    out = tmp_path / "o.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=2", "-vf", vf,
                    str(out)], check=True)
    size = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0",
                                    str(out)]).decode().strip()
    assert size == "640,360"
