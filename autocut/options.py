"""RenderOptions: every styling decision as an editable setting.

Defaults follow the user's stated preferences (vlog style): keep the original aspect ratio, plain
caption lines (no word-by-word highlight), don't change the colour. Everything is stored with the
edit (selection/project JSON) so the app can change any of it later.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel

from .editspec import EditSpec


class RenderOptions(BaseModel):
    aspect: Optional[str] = None                 # None = keep the footage's own shape
    captions: Optional[bool] = None              # None = follow the style preset
    caption_style: Literal["static", "karaoke"] = "static"
    caption_case: Literal["original", "lower", "upper"] = "original"
    caption_scale: float = 1.0                   # 1.0 = sized like the reference
    caption_position: Literal["auto", "bottom", "middle", "top"] = "auto"
    caption_speakers: Literal["me", "all"] = "me"   # only caption your own voice
    punch_ins: Optional[bool] = None             # zoom cuts inside long clips; None = like the references
    punch_in_spacing: Optional[float] = None     # seconds between zoom cuts; None = auto (≥ 4 s)
    face_follow: bool = True                     # keep faces framed when cropping
    color_match: Optional[bool] = None           # copy the references' colour grade; None = when distinct
    beat_sync: bool = True                       # cut on the beat when the reference does
    loudness_lufs: float = -14.0
    # effects: None = do what the reference videos do; True/False = your choice
    sound_effects: Optional[bool] = None
    stickers: Optional[bool] = None
    flash: Optional[bool] = None
    shake: Optional[bool] = None
    # vlog text & graphics (see elements.py): None = do what the reference videos do
    title: Optional[str] = None                  # intro title text; None = suggested from the footage
    intro_title: Optional[bool] = None
    chapter_titles: Optional[bool] = None
    commentary_text: Optional[bool] = None
    outro: Optional[bool] = None                 # outro card + fade to black
    date_stamp: Optional[bool] = None
    learned_stickers: Optional[bool] = None      # stickers lifted out of the references
    text_font: Optional[str] = None              # font for titles: sans|serif|serif_italic|script|formal_script|handwritten|pixel
    text_animation: Optional[str] = None         # none|fade|pop|slide|typewriter
    # sound (user preferences: clean-up, pause removal and ducking always on; music follows refs)
    voice_cleanup: bool = True                   # noise reduction / de-rumble / gentle compression
    remove_pauses: bool = True                   # cut "um"/"uh" and pauses longer than max_pause
    max_pause: float = 0.6
    music: Optional[bool] = None                 # None = when the references have music
    music_track: Optional[str] = None            # asset id; None = best tempo match
    music_volume: float = -16.0                  # dB under the dialogue before ducking
    music_duck: bool = True
    # cutting (see cutting.py / cutplan.py): None = like the references
    hook: Optional[bool] = None                  # best moment first, before the title
    broll: Optional[bool] = None                 # cut away to other shots while you talk
    montage: Optional[bool] = None               # quick muted shots over the music
    speed_ramps: Optional[bool] = None           # speed-ups / slow motion (in montages)
    freeze_frames: Optional[bool] = None
    transitions: Optional[bool] = None
    # picture look (see look.py): None = like the references
    look_bars: Optional[bool] = None             # cinematic black bars
    look_border: Optional[bool] = None           # coloured border around the picture
    look_vignette: Optional[bool] = None
    look_grain: Optional[bool] = None
    look_glow: Optional[bool] = None             # soft glow (only when you switch it on)
    look_leaks: Optional[bool] = None            # light leaks (only when you switch them on)

    @classmethod
    def from_spec(cls, spec: EditSpec, base: "RenderOptions | None" = None) -> "RenderOptions":
        o = (base or cls()).model_copy()
        if spec.aspect_ratio:
            o.aspect = spec.aspect_ratio
        if spec.captions is not None:
            o.captions = spec.captions
        if spec.music is not None:
            o.music = spec.music
        for k, v in (spec.options or {}).items():   # style wishes from the instruction text
            if k in cls.model_fields:
                setattr(o, k, v)
        return o
