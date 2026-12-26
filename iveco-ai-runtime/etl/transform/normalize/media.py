"""Step 3c: Normalize audio and video.
audio (any format) -> audio.wav (mono, at the sample rate speech-to-text models expect)
video (any format) -> audio.wav + frame_N.png (one frame each time the picture changes)
"""
import subprocess
from pathlib import Path

from etl.config import setting

TIMEOUT_S = setting("normalize", "media_timeout_s")
RATE = setting("normalize", "audio_sample_rate")          # what speech-to-text models expect
SCENE = setting("normalize", "video_scene_change")        # 0.1 = the picture changes by more than 10 %
MAX_WIDTH = setting("normalize", "video_frame_max_width")


def ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-v", "error", *args], check=True, capture_output=True, timeout=TIMEOUT_S)


def normalize_audio(src: Path, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    wav = out_dir / "audio.wav"
    ffmpeg("-i", str(src), "-vn", "-ac", "1", "-ar", str(RATE), str(wav))   # -vn: drop any picture
    return wav


def normalize_video(src: Path, out_dir: Path) -> tuple[Path, list[Path]]:
    wav = normalize_audio(src, out_dir)
    # keep frame 0 and every frame where the scene changes by more than SCENE (a new slide, a new shot)
    ffmpeg("-i", str(src), "-vf", rf"select='eq(n\,0)+gt(scene\,{SCENE})',scale='min({MAX_WIDTH},iw)':-2",
           "-vsync", "vfr", str(out_dir / "frame_%d.png"))
    return wav, sorted(out_dir.glob("frame_*.png"))
