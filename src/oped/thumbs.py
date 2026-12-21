"""Small still pictures of an episode, for the time bar."""
from __future__ import annotations

from pathlib import Path

from .media import FfmpegError, Tools, run

THUMB_HEIGHT = 112  # px; twice the bar's height, for high-density screens
THUMB_TIMEOUT = 20.0


def thumb_times(duration: float, count: int) -> list[float]:
    """The centres of ``count`` equal parts of the episode."""
    return [(i + 0.5) * duration / count for i in range(count)] if duration > 0 else []


def load_order(count: int) -> list[int]:
    """Every 4th picture first, then those between, so the bar is soon sketched in."""
    return sorted(range(count), key=lambda i: (i % 4 != 0, i % 2 != 0, i))


def thumbnail(tools: Tools, path: Path, t: float) -> bytes:
    """The keyframe at or before ``t`` as a PNG. Raises ``FfmpegError`` if there is none.

    A keyframe, because it needs no other frame decoded: on the bar one picture stands for
    a minute or so, and a few seconds do not show."""
    cmd = [
        tools.ffmpeg, "-v", "error", "-noaccurate_seek", "-ss", f"{t:.3f}", "-i", str(path),
        "-map", "0:v:0", "-frames:v", "1", "-vf", f"scale=iw*sar:ih,scale=-2:{THUMB_HEIGHT}",
        "-c:v", "png", "-f", "image2pipe", "-",
    ]
    data = run(cmd, timeout=THUMB_TIMEOUT).stdout
    if not data:
        raise FfmpegError(cmd, f"no frame at {t:.3f} s")
    return data
