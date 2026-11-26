"""Stage: background music library — your tracks (data/library/music/, or uploaded in the app)
plus two simple built-in beds synthesised locally (so the feature works before you add music).

Each track's tempo (BPM) and loudness are measured once with librosa and cached in SQLite by file
hash (stage "music"). An edit picks the track whose tempo is closest to the references' (half /
double time counts), starting at a strong beat, and the renderer ducks it under your voice.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from . import db
from .ffmpeg import run_ffmpeg

STAGE = "music"
VERSION = "1"
AUDIO_EXTS = {".mp3", ".m4a", ".aac", ".wav", ".ogg", ".flac", ".opus"}

# chord bed: C – Am – F – G, one chord per bar; soft kick on the beat, hat on the off-beat
_CHORDS = "(261.63*eq(i,0)+220*eq(i,1)+174.61*eq(i,2)+196*eq(i,3))"
_THIRD = "(1.26-0.071*eq(i,1))"


def _bed(bpm: float, seconds: float = 64.0) -> str:
    beat = 60.0 / bpm
    bar = 4 * beat
    i = f"floor(mod(t,{4 * bar:.4f})/{bar:.4f})"
    f = _CHORDS.replace("i", i)
    third = _THIRD.replace("i", i)
    ph = f"mod(t,{bar:.4f})"
    env = f"min(1,{ph}*3)*min(1,({bar:.4f}-{ph})*3)"
    pad = (f"0.10*{env}*(sin(2*PI*{f}*t)+0.8*sin(2*PI*{f}*{third}*t)+0.7*sin(2*PI*{f}*1.498*t)"
           f"+0.5*sin(2*PI*{f}*0.5*t))")
    bt = f"mod(t,{beat:.4f})"
    kick = f"0.35*sin(2*PI*(50+60*exp(-{bt}*30))*{bt})*exp(-{bt}*14)"
    ht = f"mod(t+{beat / 2:.4f},{beat:.4f})"
    hat = f"0.05*(random(0)*2-1)*exp(-{ht}*70)"
    return f"aevalsrc='{pad}+{kick}+{hat}':s=48000:d={seconds}"


BUILTIN = {"soft_bed_90": 90.0, "upbeat_bed_118": 118.0}


def builtin_dir() -> Path:
    from .config import get_settings

    d = get_settings().home / "library" / "builtin_music"
    d.mkdir(parents=True, exist_ok=True)
    return d


def user_dir() -> Path:
    from .library import user_dir as ud

    return ud("music")


def ensure_builtin() -> dict[str, Path]:
    out = {}
    for name, bpm in BUILTIN.items():
        p = builtin_dir() / f"{name}.m4a"
        if not p.exists():
            run_ffmpeg(["-f", "lavfi", "-i", _bed(bpm), "-af",
                        "lowpass=f=4000,aecho=0.8:0.6:60:0.25,loudnorm=I=-18:TP=-2,aresample=48000",
                        "-ac", "2", "-c:a", "aac", "-b:a", "160k", str(p)])
        out[name] = p
    return out


def analyse(path: Path) -> dict:
    """Tempo, first strong beat and duration of a track (cached by file hash)."""
    from .ingest import hash_cached

    h = hash_cached(path)
    cached = db.cache_get(h, STAGE, VERSION)
    if cached is not None:
        return cached
    import librosa

    from .ffmpeg import load_audio

    y = load_audio(path, 22050)
    dur = len(y) / 22050
    seg = y[: 22050 * 90]
    tempo, beats = librosa.beat.beat_track(y=seg, sr=22050)
    tempo = float(np.atleast_1d(tempo)[0])
    bt = librosa.frames_to_time(beats, sr=22050)
    onset = librosa.onset.onset_strength(y=seg, sr=22050)
    # start on a strong beat in the first 20 s (skips a quiet intro)
    first = 0.0
    if len(bt):
        cand = [b for b in bt if b < 20.0] or [bt[0]]
        fr = librosa.time_to_frames(cand, sr=22050)
        first = float(cand[int(np.argmax(onset[np.clip(fr, 0, len(onset) - 1)]))])
    res = {"tempo": round(tempo, 1), "first_beat": round(first, 3), "duration": round(dur, 2),
           "beats": [round(float(b), 3) for b in bt[:400]]}
    db.cache_put(h, STAGE, VERSION, res)
    return res


def list_music() -> list[dict]:
    items = []
    for f in sorted(user_dir().iterdir()):
        if f.suffix.lower() in AUDIO_EXTS:
            items.append({"id": f"user:{f.name}", "name": f.stem.replace("_", " "), "path": str(f), "source": "yours"})
    for name, p in ensure_builtin().items():
        items.append({"id": f"builtin:{name}", "name": name.replace("_", " "), "path": str(p), "source": "built-in"})
    return items


def resolve(asset_id: str) -> Path:
    src, _, name = asset_id.partition(":")
    p = user_dir() / Path(name).name if src == "user" else ensure_builtin().get(name, builtin_dir() / f"{name}.m4a")
    if not p.exists():
        raise FileNotFoundError(f"music '{asset_id}' not found")
    return p


def pick(tempo: float | None, n: int = 0) -> dict | None:
    """The track that fits the reference tempo best — your own tracks first."""
    items = list_music()
    yours = [it for it in items if it["source"] == "yours"]
    pool = yours or items
    if not pool:
        return None

    def dist(it: dict) -> float:
        t = analyse(Path(it["path"]))["tempo"] or 100.0
        if not tempo:
            return 0.0
        return min(abs(np.log2(t / tempo)), abs(np.log2(2 * t / tempo)), abs(np.log2(t / (2 * tempo))))

    ranked = sorted(pool, key=dist)
    it = ranked[n % len(ranked)]
    return {**it, **analyse(Path(it["path"]))}
