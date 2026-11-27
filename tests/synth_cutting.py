"""Synthetic reference with cutting elements: dip-to-black, B-roll (talking over shots with no
face), whip pan, a 4× speed-up, a freeze frame, a montage over music, slow motion, a glitch and a
dissolve. Built from real footage pieces with FFmpeg."""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

W, H, FPS = 960, 540, 30
V = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,fps={FPS},format=yuv420p"
A = "aresample=48000,aformat=channel_layouts=stereo"


def _ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


def make_reference(out: Path, footage: Path, music: Path) -> dict:
    tmp = Path(tempfile.mkdtemp())
    enc = ["-c:v", "libx264", "-crf", "16", "-preset", "veryfast", "-c:a", "aac", "-ar", "48000", "-ac", "2"]
    parts = []

    def talk(name, ss, d, vf_extra="", af_extra=""):
        p = tmp / f"{name}.mp4"
        _ff("-ss", str(ss), "-t", str(d), "-i", str(footage), "-vf", V + vf_extra, "-af", A + af_extra, *enc, str(p))
        parts.append(p)
        return p

    talk("p1", 10, 4, ",fade=t=out:st=3.75:d=0.25")                                   # dip to black →
    # B-roll: talking continues over a shot with no face
    p = tmp / "p2.mp4"
    _ff("-f", "lavfi", "-i", f"mandelbrot=s={W}x{H}:r={FPS}", "-ss", "40", "-t", "4", "-i", str(footage),
        "-filter_complex", f"[0:v]fade=t=in:d=0.25,{V},avgblur=sizeX=24:sizeY=1:enable='gte(t,3.8)'[v];[1:a]{A}[a]",
        "-map", "[v]", "-map", "[a]", "-t", "4", *enc, str(p))
    parts.append(p)
    talk("p3", 60, 4, ",avgblur=sizeX=24:sizeY=1:enable='lt(t,0.2)'")                 # ← whip
    # speed-up: 8 s of footage in 2 s, music underneath
    p = tmp / "p4.mp4"
    _ff("-ss", "70", "-t", "8", "-i", str(footage), "-ss", "5", "-i", str(music),
        "-filter_complex", f"[0:v]setpts=PTS/4,{V}[v];[1:a]{A}[a]", "-map", "[v]", "-map", "[a]", "-t", "2", *enc, str(p))
    parts.append(p)
    talk("p5", 80, 3.2, ",trim=0:2,setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration=1.2")   # freeze
    # montage: 6 quick shots over music
    shots = []
    for k, ss in enumerate((15, 33, 52, 77, 95, 120)):
        s = tmp / f"m{k}.mp4"
        _ff("-ss", str(ss), "-t", "0.8", "-i", str(footage), "-vf", V, "-an", "-c:v", "libx264", "-crf", "16", str(s))
        shots.append(s)
    lst = tmp / "m.txt"
    lst.write_text("".join(f"file '{s}'\n" for s in shots))
    p = tmp / "p6.mp4"
    _ff("-f", "concat", "-safe", "0", "-i", str(lst), "-ss", "20", "-i", str(music), "-map", "0:v", "-map", "1:a",
        "-t", "4.8", *enc, str(p))
    parts.append(p)
    # slow motion: 0.75 s of footage smoothly stretched to 3 s
    p = tmp / "p7.mp4"
    _ff("-ss", "100", "-t", "0.75", "-i", str(footage), "-ss", "30", "-i", str(music),
        "-filter_complex", f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
        f"minterpolate=fps=120:mi_mode=mci,setpts=4*PTS,fps={FPS},setsar=1,format=yuv420p[v];[1:a]{A}[a]",
        "-map", "[v]", "-map", "[a]", "-t", "3", *enc, str(p))
    parts.append(p)
    talk("p8", 110, 4, ",rgbashift=rh=-10:bh=10:enable='lt(t,0.25)'")                 # glitch in
    # dissolve between two talking shots
    a, b = tmp / "da.mp4", tmp / "db.mp4"
    _ff("-ss", "125", "-t", "4", "-i", str(footage), "-vf", V, "-af", A, *enc, str(a))
    _ff("-ss", "135", "-t", "4", "-i", str(footage), "-vf", V, "-af", A, *enc, str(b))
    p = tmp / "p9.mp4"
    _ff("-i", str(a), "-i", str(b), "-filter_complex",
        "[0:v][1:v]xfade=transition=dissolve:duration=0.6:offset=3.4[v];[0:a][1:a]acrossfade=d=0.6[a]",
        "-map", "[v]", "-map", "[a]", *enc, str(p))
    parts.append(p)
    lst = tmp / "all.txt"
    lst.write_text("".join(f"file '{x}'\n" for x in parts))
    _ff("-f", "concat", "-safe", "0", "-i", str(lst), *enc, str(out))
    return {"parts": [x.name for x in parts]}


if __name__ == "__main__":
    import sys

    print(make_reference(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])))
