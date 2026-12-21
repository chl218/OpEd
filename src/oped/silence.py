"""Extend a cut over the silence around it.

Matching finds the music, but the gap before and after it belongs to the OP/ED as well: the
last scene fades out, the screen stays black for some seconds, and only then the credits
music starts. ``fill_silence`` moves each end of a cut outwards over the silence next to it,
and on through the fade beyond, which is only followed while the picture is black: a quiet
sound under a visible scene is part of the scene.
"""
from __future__ import annotations

import re

import numpy as np

from .fingerprint import SAMPLE_RATE
from .media import MediaInfo, Tools, run

HOP = 0.05            # s per level
SILENCE_DB = -50.0    # at or below this counts as silence (0 dB is full scale)
MIN_SILENCE = 0.15    # s; shorter is a gap between two notes
SEARCH = 1.5          # s outside the end of a cut within which a silence must begin
INSIDE = 1.0          # s; the search begins this far inside the cut, whose ends may be a bit off
REACH = 15.0          # s; the furthest an end moves
FADE_SMOOTH = 0.5     # s over which the level is averaged to follow a fade
FADE_DIP = 1.5        # dB the level may drop again before the fade counts as over
FADE_STALL = 1.0      # s without getting louder that end a fade as well
FADE_TOP = 3.0        # dB below the loudest point of the fade: where it can first be heard
BLACK_SLACK = 0.5     # s between the silence and the black picture that belongs to it
_FLOOR = 1e-6         # -120 dB


def quiet_reach(db: np.ndarray) -> tuple[int, int]:
    """How far the silence near a cut's end reaches, and how far with the fade after it.

    ``db`` are the levels going outwards, from INSIDE before that end; the results count
    levels. Without a silence both are 0."""
    best = (0, 0)
    run_start = None
    for i, quiet in enumerate([*(db <= SILENCE_DB), False]):
        if quiet and run_start is None:
            run_start = i
        elif not quiet and run_start is not None:
            if (run_start * HOP <= INSIDE + SEARCH and (i - run_start) * HOP >= MIN_SILENCE - 1e-9
                    and i - run_start > best[1] - best[0]):
                best = (run_start, i)
            run_start = None
    silence = best[1]
    if silence == 0:
        return 0, 0
    beyond = db[silence:]
    k = round(FADE_SMOOTH / HOP)
    if len(beyond) < k:
        return silence, silence
    smooth = np.convolve(beyond, np.ones(k) / k, "valid")
    top = 0
    for i in range(1, len(smooth)):
        if smooth[i] > smooth[top]:
            top = i
        elif smooth[i] < smooth[top] - FADE_DIP or (i - top) * HOP >= FADE_STALL:
            break
    return silence, silence + int(np.argmax(beyond >= smooth[top] - FADE_TOP))


def _levels(tools: Tools, info: MediaInfo, start: float, end: float) -> np.ndarray:
    """dB per HOP of the main audio track, from ``start`` to ``end``."""
    stream = info.primary_audio()
    if stream is None or end - start < HOP:
        return np.zeros(0)
    data = run([
        tools.ffmpeg, "-v", "error", "-nostdin", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}",
        "-i", str(info.path), "-map", f"0:{stream.index}", "-ac", "1", "-ar", str(SAMPLE_RATE),
        "-f", "f32le", "-",
    ]).stdout
    n = round(SAMPLE_RATE * HOP)
    pcm = np.frombuffer(data[:len(data) // (4 * n) * (4 * n)], dtype="<f4").reshape(-1, n)
    return 20 * np.log10(np.sqrt((pcm.astype(np.float64) ** 2).mean(axis=1)) + _FLOOR)


def _black_spans(tools: Tools, info: MediaInfo, start: float, end: float) -> list[tuple[float, float]]:
    """When the picture is black; a few credits on it do not matter."""
    if info.video() is None:
        return []
    err = run([
        tools.ffmpeg, "-v", "info", "-nostdin", "-nostats", "-copyts", "-ss", f"{start:.3f}",
        "-to", f"{end:.3f}", "-i", str(info.path), "-map", "0:v:0",
        "-vf", "blackdetect=d=0.1:pic_th=0.97", "-f", "null", "-",
    ]).stderr.decode("utf-8", "replace")
    return [(float(a), float(b)) for a, b in
            re.findall(r"black_start:([\d.]+) black_end:([\d.]+)", err)]


def fill_silence(tools: Tools, info: MediaInfo, start: float, end: float) -> tuple[float, float]:
    """``start`` and ``end`` moved outwards over the silence next to them, if there is any;
    never inwards. Raises ``FfmpegError`` if the file cannot be read."""
    lo, hi = max(0.0, start - REACH), min(info.duration, end + REACH)
    inside = min(INSIDE, (end - start) / 2)
    new_start, new_end = start, end

    begin = start + inside
    silence, fade = quiet_reach(_levels(tools, info, lo, begin)[::-1])
    if silence:
        edge = begin - silence * HOP
        if fade > silence:
            black = next((a for a, b in _black_spans(tools, info, lo, begin)
                          if a <= edge <= b + BLACK_SLACK), edge)
            edge = max(begin - fade * HOP, black)
        new_start = min(start, edge if edge >= HOP else 0.0)

    begin = end - inside
    silence, fade = quiet_reach(_levels(tools, info, begin, hi))
    if silence:
        edge = begin + silence * HOP
        if fade > silence:
            black = next((b for a, b in _black_spans(tools, info, begin, hi)
                          if a - BLACK_SLACK <= edge <= b), edge)
            edge = min(begin + fade * HOP, black)
        new_end = max(end, edge if edge <= info.duration - 2 * HOP else info.duration)
    return new_start, new_end
