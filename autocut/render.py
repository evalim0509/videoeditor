"""Stage: render a timeline of clips from the ORIGINAL files.

1. Each clip is cut frame-accurately from its original (seek + exact frame count), normalised the
   same way as proxies (upright, HDR→SDR, constant frame rate) plus optional per-clip filters
   (crop / colour from style matching), into a near-lossless intermediate.
2. Audio of each clip is extracted with a short tail taken from the silence after the cut, and
   consecutive clips are joined with equal-power crossfades. The tail is limited so it never reaches
   the next word (never cut mid-word), and the total audio length equals the video length exactly.
3. The joined audio is loudness-normalised to -14 LUFS (two-pass EBU R128 loudnorm), muxed with the
   concatenated video, optional burned-in subtitles (ASS) are applied, and H.264/AAC MP4 is written.
   A lightweight 540p preview for phone streaming is written next to it.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from . import db
from .config import get_settings
from .ffmpeg import run_ffmpeg
from .media import AUDIO_SYNC_FILTER, normalize_video_filters

TARGET_LUFS = -14.0
TRUE_PEAK = -1.0
MAX_XFADE = 0.08      # seconds of audio crossfade between clips
MIN_XFADE = 0.01
AUDIO_RATE = 48000


@dataclass
class TimelineClip:
    hash: str
    start: float
    end: float
    video_filters: list[str] | None = None   # extra filters after normalisation (crop, colour...)
    xfade_room: float | None = None          # silence available after `end` (computed if None)
    speed: float = 1.0                       # 2.0 = twice as fast, 0.5 = slow motion
    freeze: float = 0.0                      # seconds the last frame is held (sound: silence)
    mute: bool = False                       # no original sound (montage, B-roll, timelapse)

    def frames(self, fps: float) -> int:
        return max(1, int(round(((self.end - self.start) / max(0.05, self.speed) + max(0.0, self.freeze)) * fps)))


# Dialogue clean-up: rumble cut, adaptive FFT noise reduction (tracks the noise floor), gentle
# compression so quiet and loud words sit closer together. Mild on purpose: voices stay natural.
VOICE_CLEANUP = ("highpass=f=80,afftdn=nr=12:nf=-35:tn=1:tr=1,"
                 "acompressor=threshold=-24dB:ratio=2:attack=15:release=200:makeup=1.5")


def _atempo(speed: float) -> str:
    """atempo chain for any speed (each stage 0.5–2.0)."""
    parts, s = [], speed
    while s > 2.0:
        parts.append("atempo=2.0")
        s /= 2.0
    while s < 0.5:
        parts.append("atempo=0.5")
        s /= 0.5
    parts.append(f"atempo={s:.4f}")
    return ",".join(parts)


def _even(x: float) -> int:
    return int(round(x / 2)) * 2


def frame_snap(t: float, fps: float) -> float:
    return round(t * fps) / fps


def silence_after(file_hash: str, t: float) -> float:
    """Seconds of word-free audio after time t in this file (from the cached transcript)."""
    from .transcribe import get_transcript

    tr = get_transcript(file_hash)
    media = db.get_media(file_hash)
    dur = media["meta"]["duration"]
    if not tr or not tr["words"]:
        return dur - t
    nxt = [w["start"] for w in tr["words"] if w["start"] >= t - 1e-3]
    return max(0.0, (min(nxt) if nxt else dur) - t - 0.01)


def _loudnorm_measure(wav: Path, target: float = TARGET_LUFS) -> dict:
    p = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-i", str(wav), "-af",
                        f"loudnorm=I={target}:TP={TRUE_PEAK}:LRA=11:print_format=json",
                        "-f", "null", "-"], capture_output=True, text=True)
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", p.stderr, re.S)
    if not m:
        raise RuntimeError("loudnorm measurement failed:\n" + p.stderr[-1500:])
    return json.loads(m.group(0))


def measure_lufs(path: Path) -> float:
    p = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-i", str(path), "-map", "0:a:0",
                        "-af", "ebur128=peak=true", "-f", "null", "-"], capture_output=True, text=True)
    m = re.findall(r"I:\s+(-?[\d.]+) LUFS", p.stderr)
    return float(m[-1]) if m else float("nan")


def render_timeline(clips: list[TimelineClip], out: Path, *, fps: float | None = None,
                    size: tuple[int, int] | None = None, subtitles: Path | None = None,
                    preview: bool = True, crf: int = 18, fontsdir: Path | None = None,
                    loudness: float = TARGET_LUFS, overlays: list[dict] | None = None,
                    sfx: list[dict] | None = None, flashes: list[tuple[float, float]] | None = None,
                    fades: list[dict] | None = None, music: list[dict] | None = None,
                    voice_cleanup: bool = False, videos: list[dict] | None = None,
                    look: list[str] | None = None, transitions: list[dict] | None = None,
                    progress: Callable[[str, float], None] | None = None) -> dict:
    """overlays: stickers [{path, t0, t1, x, y (centre, 0..1), w (fraction of width), rotation}]
    sfx: sound effects [{path, t, gain_db}] mixed in before loudness normalisation
    flashes: [(t0, t1)] white flash frames on the output timeline
    fades: [{"t0", "t1", "kind": "in"|"out", "color": "black"|"white"}] fade the picture (and the
           sound, for a fade-out at the very end / fade-in at the very start)
    music: [{"path", "t0", "t1", "seek", "gain_db", "duck"}] background music; with duck it drops
           under the dialogue (sidechain compression keyed by the voice)
    voice_cleanup: denoise / de-rumble / compress the dialogue before mixing
    videos: [{"hash", "src", "t0", "t1", "x", "y", "w", "mode"}] video overlays from other footage
           (mode "full" = B-roll cutaway over the picture, "pip" = small window), muted
    look: extra filters applied to the whole picture (grain, vignette, glow, borders)
    transitions: [{"t", "kind", "dur"}] at cuts: dip_black / dip_white / whip / glitch / zoom"""
    if not clips:
        raise ValueError("Nothing to render: the timeline is empty.")
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    medias = [db.get_media(c.hash) for c in clips]
    first = medias[0]["meta"]
    fps = fps or first.get("fps") or 30.0
    if size is None:
        size = (first["display_width"], first["display_height"])
    W, H = _even(size[0]), _even(size[1])
    work = get_settings().home / "renders" / uuid.uuid4().hex[:12]
    work.mkdir(parents=True, exist_ok=True)

    def prog(stage: str, x: float) -> None:
        if progress:
            progress(stage, x)

    try:
        seg_videos, seg_audios, frames, xfades = [], [], [], []
        n = len(clips)
        for i, (c, m) in enumerate(zip(clips, medias)):
            prog(f"cutting clip {i + 1}/{n}", i / n * 0.7)
            src = Path(m["path"])
            meta = m["meta"]
            s = frame_snap(c.start, fps)
            nf = c.frames(fps)
            frames.append(nf)
            dur = nf / fps
            vf = normalize_video_filters(meta, fps=fps)
            if abs(c.speed - 1.0) > 1e-3:
                vf += [f"setpts=PTS/{c.speed:.4f}", f"fps={fps}"]
            vf += list(c.video_filters or [])
            if c.freeze > 0:   # end the clip, then hold its last frame
                src_frames = max(1, int(round((c.end - c.start) / max(0.05, c.speed) * fps)))
                vf += [f"trim=end_frame={src_frames}", "setpts=PTS-STARTPTS",
                       f"tpad=stop_mode=clone:stop_duration={c.freeze:.3f}"]
            # fit into the output frame (scale + pad only if the clip's shape differs)
            vf += [f"scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos",
                   f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black", "setsar=1", "format=yuv420p"]
            v_out = work / f"v{i:03d}.mkv"
            run_ffmpeg(["-ss", f"{s:.6f}", "-i", str(src), "-map", "0:v:0", "-vf", ",".join(vf),
                        "-frames:v", str(nf), "-fps_mode", "cfr", "-an",
                        "-c:v", "libx264", "-preset", "superfast", "-crf", "10",
                        "-pix_fmt", "yuv420p", str(v_out)])
            seg_videos.append(v_out)

            # audio: clip + tail (for the crossfade into the next clip)
            room = c.xfade_room if c.xfade_room is not None else silence_after(c.hash, c.end)
            xf = 0.0 if i == n - 1 or c.freeze > 0 or c.mute or abs(c.speed - 1) > 1e-3 else max(0.0, min(MAX_XFADE, room))
            xfades.append(xf)
            a_out = work / f"a{i:03d}.wav"
            if meta.get("has_audio") and not c.mute:
                af = AUDIO_SYNC_FILTER + ",aformat=channel_layouts=stereo"
                if abs(c.speed - 1.0) > 1e-3:
                    af += "," + _atempo(c.speed)
                run_ffmpeg(["-ss", f"{s:.6f}", "-i", str(src), "-map", "0:a:0", "-vn",
                            "-af", af, "-ar", str(AUDIO_RATE), "-ac", "2",
                            "-t", f"{(c.end - c.start) / c.speed + xf:.6f}",
                            "-c:a", "pcm_s16le", str(a_out)])
            else:
                run_ffmpeg(["-f", "lavfi", "-i", f"anullsrc=r={AUDIO_RATE}:cl=stereo",
                            "-t", f"{dur + xf:.6f}", "-c:a", "pcm_s16le", str(a_out)])
            seg_audios.append(a_out)

        # ---- join audio with crossfades (equal power); total = sum of clip durations
        prog("mixing audio", 0.72)
        joined = work / "audio_joined.wav"
        if n == 1:
            shutil.copy(seg_audios[0], joined)
        else:
            inputs, graph = [], []
            for a in seg_audios:
                inputs += ["-i", str(a)]
            # pad each segment to its exact length so rounding never accumulates drift
            for i in range(n):
                L = frames[i] / fps + xfades[i]
                graph.append(f"[{i}:a]apad,atrim=0:{L:.6f},asetpts=PTS-STARTPTS[s{i}]")
            prev = "s0"
            for i in range(1, n):
                d = xfades[i - 1]
                lab = f"x{i}"
                if d >= MIN_XFADE:
                    graph.append(f"[{prev}][s{i}]acrossfade=d={d:.4f}:c1=qsin:c2=qsin[{lab}]")
                else:
                    graph.append(f"[{prev}][s{i}]concat=n=2:v=0:a=1[{lab}]")
                prev = lab
            run_ffmpeg(inputs + ["-filter_complex", ";".join(graph), "-map", f"[{prev}]",
                                 "-c:a", "pcm_s16le", str(joined)])

        total_len = sum(frames) / fps
        if voice_cleanup:
            prog("cleaning up the voice", 0.73)
            clean = work / "audio_clean.wav"
            run_ffmpeg(["-i", str(joined), "-af", VOICE_CLEANUP, "-c:a", "pcm_s16le", str(clean)])
            joined = clean
        # ---- background music, ducked under the voice
        if music:
            prog("adding music", 0.74)
            mixed = work / "audio_music.wav"
            ins, g = ["-i", str(joined)], []
            keys = [k for k, m in enumerate(music) if m.get("duck", True)]
            # the ducking is driven by the voice levelled to -20 LUFS, so the music dips by the same
            # amount (~10-12 dB) whether you recorded loud or quiet
            lv = measure_lufs(joined)
            kgain = 0.0 if lv != lv or lv < -60 else float(np.clip(-20.0 - lv, -20, 30))
            g.append(f"[0:a]asplit={1 + len(keys)}[dlg]" + "".join(f"[kr{k}]" for k in keys))
            for k in keys:
                g.append(f"[kr{k}]volume={kgain:.1f}dB[key{k}]")
            outs = ["[dlg]"]
            for k, m in enumerate(music):
                ins += ["-stream_loop", "-1", "-ss", f"{max(0.0, m.get('seek', 0.0)):.3f}", "-i", str(m["path"])]
                t0, t1 = max(0.0, m["t0"]), min(total_len, m["t1"])
                d = max(0.1, t1 - t0)
                fd = min(1.5, d / 4)
                ms = int(round(t0 * 1000))
                chain = (f"[{k + 1}:a]aformat=channel_layouts=stereo,aresample={AUDIO_RATE},atrim=0:{d:.3f},"
                         f"asetpts=PTS-STARTPTS,volume={m.get('gain_db', -16):.1f}dB,"
                         f"afade=t=in:d={fd:.2f},afade=t=out:st={d - fd:.3f}:d={fd:.2f},adelay={ms}|{ms},apad")
                if k in keys:
                    g.append(chain + f"[mu{k}]")
                    g.append(f"[mu{k}][key{k}]sidechaincompress=threshold=0.015:ratio=6:attack=20:release=500:"
                             f"knee=3:makeup=1:level_sc=3[md{k}]")
                    outs.append(f"[md{k}]")
                else:
                    g.append(chain + f"[md{k}]")
                    outs.append(f"[md{k}]")
            g.append("".join(outs) + f"amix=inputs={len(outs)}:normalize=0:duration=first[m]")
            run_ffmpeg(ins + ["-filter_complex", ";".join(g), "-map", "[m]", "-t", f"{total_len:.6f}",
                              "-c:a", "pcm_s16le", str(mixed)])
            joined = mixed

        # ---- sound effects on top of the dialogue
        if sfx:
            mixed = work / "audio_fx.wav"
            ins, g = ["-i", str(joined)], []
            for k, e in enumerate(sfx):
                ins += ["-i", str(e["path"])]
                ms = max(0, int(round(e["t"] * 1000)))
                g.append(f"[{k + 1}:a]aformat=channel_layouts=stereo,aresample={AUDIO_RATE},"
                         f"volume={e.get('gain_db', -6):.1f}dB,adelay={ms}|{ms}[f{k}]")
            g.append("[0:a]" + "".join(f"[f{k}]" for k in range(len(sfx))) +
                     f"amix=inputs={len(sfx) + 1}:normalize=0:duration=first[m]")
            run_ffmpeg(ins + ["-filter_complex", ";".join(g), "-map", "[m]", "-c:a", "pcm_s16le", str(mixed)])
            joined = mixed

        # ---- loudness: two-pass loudnorm to -14 LUFS
        prog("normalising loudness", 0.78)
        meas = _loudnorm_measure(joined, loudness)
        loud = work / "audio_loud.wav"
        ln = (f"loudnorm=I={loudness}:TP={TRUE_PEAK}:LRA=11:measured_I={meas['input_i']}:"
              f"measured_TP={meas['input_tp']}:measured_LRA={meas['input_lra']}:"
              f"measured_thresh={meas['input_thresh']}:offset={meas['target_offset']}:linear=true")
        run_ffmpeg(["-i", str(joined), "-af", ln + f",aresample={AUDIO_RATE}", "-ar", str(AUDIO_RATE),
                    "-c:a", "pcm_s16le", str(loud)])
        # loudnorm can fall short when very quiet audio would exceed the peak limit; finish with
        # a gain correction into a look-ahead true-peak limiter (latency-compensated: no A/V shift)
        got = measure_lufs(loud)
        if abs(got - loudness) > 0.3:
            fixed = work / "audio_fixed.wav"
            lim = 10 ** ((TRUE_PEAK - 0.5) / 20)
            run_ffmpeg(["-i", str(loud), "-af",
                        f"volume={loudness - got + 0.4:.2f}dB,"
                        f"alimiter=limit={lim:.4f}:attack=5:release=60:latency=1:level=disabled",
                        "-ar", str(AUDIO_RATE), "-c:a", "pcm_s16le", str(fixed)])
            loud = fixed

        # ---- concat video, burn subtitles, encode final
        prog("encoding final video", 0.82)
        lst = work / "list.txt"
        lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in seg_videos))
        total = sum(frames) / fps
        def esc(p: Path) -> str:
            return str(p).replace("\\", "/").replace(":", r"\:").replace("'", r"\'")

        extra_in: list[str] = []
        graph = ["[0:v]setpts=PTS-STARTPTS[b0]"]
        cur = "b0"
        for k, (a, b) in enumerate(flashes or []):
            graph.append(f"[{cur}]drawbox=x=0:y=0:w=iw:h=ih:color=white@0.8:t=fill:"
                         f"enable='between(t,{a:.3f},{b:.3f})'[fl{k}]")
            cur = f"fl{k}"
        for k, tr in enumerate(transitions or []):
            c, d = tr["t"], max(0.08, tr.get("dur", 0.4))
            a, b = max(0.0, c - d / 2), c + d / 2
            kind = tr["kind"]
            if kind in ("dip_black", "dip_white"):
                col = "black" if kind == "dip_black" else "white"
                # brightness dip: fade a solid colour in and out over the cut
                graph.append(f"color={col}:s={W}x{H}:r={fps}:d={d:.3f},format=rgba,"
                             f"fade=t=in:st=0:d={d / 2:.3f}:alpha=1,fade=t=out:st={d / 2:.3f}:d={d / 2:.3f}:alpha=1,"
                             f"setpts=PTS+{a:.3f}/TB[tc{k}]")
                graph.append(f"[{cur}][tc{k}]overlay=eof_action=pass[tr{k}]")
            elif kind == "whip":
                graph.append(f"[{cur}]avgblur=sizeX={max(8, W // 30)}:sizeY=1:enable='between(t,{a:.3f},{b:.3f})'[tr{k}]")
            elif kind == "glitch":
                graph.append(f"[{cur}]rgbashift=rh=-{max(4, W // 120)}:bh={max(4, W // 120)}:enable='between(t,{a:.3f},{b:.3f})',"
                             f"noise=alls=40:allf=t:enable='between(t,{a:.3f},{b:.3f})'[tr{k}]")
            elif kind == "zoom":
                graph.append(f"[{cur}]gblur=sigma=6:enable='between(t,{a:.3f},{b:.3f})'[tr{k}]")
            else:
                continue
            cur = f"tr{k}"
        vid_base = 2 + len(overlays or [])
        for k, v in enumerate(videos or []):
            idx = vid_base + k
            vm = db.get_media(v["hash"])
            vd = max(0.1, v["t1"] - v["t0"])
            extra_vids = ["-ss", f"{max(0.0, v['src']):.3f}", "-t", f"{vd:.3f}", "-i", str(vm["path"])]
            v["_args"] = extra_vids
            norm = ",".join(normalize_video_filters(vm["meta"], fps=fps))
            if v.get("mode", "full") == "full":
                prep = (f"[{idx}:v]{norm},scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1")
                pos = "x=0:y=0"
            else:
                pw = _even(max(32, v.get("w", 0.33) * W))
                prep = (f"[{idx}:v]{norm},scale={pw}:-2,setsar=1,pad=iw+8:ih+8:4:4:color=white")
                pos = f"x={v.get('x', 0.75) * W:.1f}-overlay_w/2:y={v.get('y', 0.3) * H:.1f}-overlay_h/2"
            graph.append(prep + f",setpts=PTS-STARTPTS+{v['t0']:.3f}/TB[vv{k}]")
            graph.append(f"[{cur}][vv{k}]overlay={pos}:eof_action=pass:enable='between(t,{v['t0']:.3f},{v['t1']:.3f})'[vo{k}]")
            cur = f"vo{k}"
        if look:
            graph.append(f"[{cur}]" + ",".join(look) + "[lk]")
            cur = "lk"
        for k, o in enumerate(overlays or []):
            idx = 2 + k
            extra_in += ["-loop", "1", "-i", str(o["path"])]
            px = max(8, int(round(o.get("w", 0.12) * W)))
            rot = float(o.get("rotation", 0) or 0)
            prep = f"[{idx}:v]format=rgba,scale={px}:-1"
            if abs(rot) > 0.5:
                prep += f",rotate={rot * 3.14159265 / 180:.4f}:c=none:ow=rotw({rot * 3.14159265 / 180:.4f}):oh=roth({rot * 3.14159265 / 180:.4f})"
            graph.append(prep + f"[st{k}]")
            graph.append(f"[{cur}][st{k}]overlay=x={o['x'] * W:.1f}-overlay_w/2:y={o['y'] * H:.1f}-overlay_h/2:"
                         f"enable='between(t,{o['t0']:.3f},{o['t1']:.3f})':eof_action=pass[ov{k}]")
            cur = f"ov{k}"
        if subtitles:
            graph.append(f"[{cur}]subtitles='{esc(subtitles)}'" +
                         (f":fontsdir='{esc(fontsdir)}'" if fontsdir and fontsdir.exists() else "") + "[sub]")
            cur = "sub"
        amap = "1:a:0"
        afx = []
        for k, f in enumerate(fades or []):
            d = max(0.05, f["t1"] - f["t0"])
            graph.append(f"[{cur}]fade=t={f['kind']}:st={f['t0']:.3f}:d={d:.3f}:color={f.get('color', 'black')}[fd{k}]")
            cur = f"fd{k}"
            if (f["kind"] == "out" and f["t1"] >= total - 0.05) or (f["kind"] == "in" and f["t0"] <= 0.05):
                afx.append(f"afade=t={f['kind']}:st={f['t0']:.3f}:d={d:.3f}")
        if afx:
            graph.append("[1:a]" + ",".join(afx) + "[aout]")
            amap = "[aout]"
        for v in videos or []:
            extra_in += v.pop("_args")
        tmp_out = out.with_suffix(".part.mp4")
        run_ffmpeg(["-f", "concat", "-safe", "0", "-i", str(lst), "-i", str(loud), *extra_in,
                    "-filter_complex", ";".join(graph), "-map", f"[{cur}]", "-map", amap,
                    "-c:v", "libx264", "-preset", "fast", "-crf", str(crf), "-pix_fmt", "yuv420p",
                    "-profile:v", "high", "-r", f"{fps}", "-fps_mode", "cfr",
                    "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
                    "-c:a", "aac", "-b:a", "192k", "-ar", str(AUDIO_RATE),
                    "-t", f"{total:.6f}", "-movflags", "+faststart", str(tmp_out)],
                   duration=total, progress=lambda f: prog("encoding final video", 0.82 + 0.13 * f))
        tmp_out.replace(out)

        prev_path = None
        if preview:
            prog("making phone preview", 0.96)
            prev_path = out.with_name(out.stem + ".preview.mp4")
            ph = 540
            run_ffmpeg(["-i", str(out), "-vf", f"scale='if(gt(iw,ih),-2,{ph})':'if(gt(iw,ih),{ph},-2)'",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-maxrate", "1500k",
                        "-bufsize", "3000k", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart",
                        str(prev_path)])
        prog("done", 1.0)
        return {"output": str(out), "preview": str(prev_path) if prev_path else None,
                "duration": round(total, 3), "frames": sum(frames), "fps": fps, "size": [W, H],
                "clip_frames": frames, "crossfades": [round(x, 3) for x in xfades[:-1]],
                "loudness_in": float(meas["input_i"])}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def clips_from_selection(sel: dict) -> list[TimelineClip]:
    return [TimelineClip(c["hash"], float(c["start"]), float(c["end"])) for c in sel["clips"]]
