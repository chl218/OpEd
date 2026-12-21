"""Small still pictures of an episode, for the time bar."""
from __future__ import annotations

from pathlib import Path

from .media import FfmpegError, Tools, run

THUMB_HEIGHT = 112  # px; twice the bar's height, for high-density screens
THUMB_TIMEOUT = 20.0
BASE_FRAMES = 24  # pictures for the whole episode; zooming in asks for more


def frame_time(i: int, count: int, duration: float) -> float:
    """The centre of part ``i`` when the episode is split in ``count`` equal parts."""
    return (i + 0.5) * duration / count


def thumb_times(duration: float, count: int) -> list[float]:
    return [frame_time(i, count, duration) for i in range(count)] if duration > 0 else []


def load_order(count: int) -> list[int]:
    """Every 4th picture first, then those between, so the bar is soon sketched in."""
    return sorted(range(count), key=lambda i: (i % 4 != 0, i % 2 != 0, i))


def thumbnail(tools: Tools, path: Path, t: float, exact: bool = False) -> bytes:
    """The keyframe at or before ``t``, or the ``exact`` frame, as a PNG. Raises
    ``FfmpegError`` if there is none.

    A keyframe needs no other frame decoded, and with the whole episode on the bar one
    picture stands for a minute or so: a few seconds do not show. Zoomed in, they do."""
    cmd = [
        tools.ffmpeg, "-v", "error", *([] if exact else ["-noaccurate_seek"]), "-ss", f"{t:.3f}", "-i", str(path),
        "-map", "0:v:0", "-frames:v", "1", "-vf", f"scale=iw*sar:ih,scale=-2:{THUMB_HEIGHT}",
        "-c:v", "png", "-f", "image2pipe", "-",
    ]
    data = run(cmd, timeout=THUMB_TIMEOUT).stdout
    if not data:
        raise FfmpegError(cmd, f"no frame at {t:.3f} s")
    return data
