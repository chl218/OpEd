"""Extend a cut over the gap around it: to the edge of the black picture, or of the silence.

Matching finds the music, but an OP/ED begins where the picture goes black before it, often
seconds earlier, and ends where the black after it ends. ``fill_gap`` moves each end of a cut
outwards to there. Where the picture does not go black, the silence next to the cut decides.

"Black" is two different things here. *Blank* is a picture with nothing on it. *Dark* also
allows a little that is bright, such as credits; but stars or a title on black look the same.
So only blank counts, except that an ending is followed back over its credits (dark) to the
first blank picture before them. A scene fading in or out still shows a few bright dots in
the blank picture's outermost frames; those frames are left to the scene.
"""
from __future__ import annotations

import re
from typing import Literal

import numpy as np

from .fingerprint import SAMPLE_RATE
from .media import MediaInfo, Tools, run

Span = tuple[float, float]

HOP = 0.05            # s per level
SILENCE_DB = -50.0    # at or below this counts as silence (0 dB is full scale)
MIN_SILENCE = 0.15    # s; shorter is a gap between two notes
SEARCH = 1.5          # s outside the end of a cut within which a gap must begin
INSIDE = 1.0          # s; the search begins this far inside the cut, whose ends may be a bit off
REACH = 15.0          # s; the furthest an end moves
BLANK, DARK, CLEAN = 0.999, 0.97, 1.0  # share of the picture that must be black
_FLOOR = 1e-6         # -120 dB


def quiet_reach(db: np.ndarray) -> int:
    """How far the silence near a cut's end reaches, 0 if there is none.

    ``db`` are the levels going outwards, from INSIDE before that end; the result counts
    levels."""
    best = (0, 0)
    begin = None
    for i, quiet in enumerate([*(db <= SILENCE_DB), False]):
        if quiet and begin is None:
            begin = i
        elif not quiet and begin is not None:
            if (begin * HOP <= INSIDE + SEARCH and (i - begin) * HOP >= MIN_SILENCE - 1e-9
                    and i - begin > best[1] - best[0]):
                best = (begin, i)
            begin = None
    return best[1]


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


def _black(tools: Tools, info: MediaInfo, start: float, end: float) -> tuple[list[Span], list[Span]]:
    """When the picture is blank, and when it is dark, between ``start`` and ``end``."""
    if info.video() is None or end - start < HOP:
        return [], []
    err = run([
        tools.ffmpeg, "-v", "info", "-nostdin", "-nostats", "-copyts", "-ss", f"{start:.3f}",
        "-to", f"{end:.3f}", "-i", str(info.path), "-map", "0:v:0",
        "-vf", ",".join(f"blackdetect=d=0.1:pix_th=0.05:pic_th={share}"
                         for share in (BLANK, DARK, CLEAN)),
        "-f", "null", "-",
    ]).stderr.decode("utf-8", "replace")
    spans: tuple[list[Span], ...] = ([], [], [])
    for which, a, b in re.findall(
            r"blackdetect_(\d)\b.*?black_start:([\d.]+) black_end:([\d.]+)", err):
        spans[int(which)].append((float(a), float(b)))
    blank, dark, clean = spans
    return [_trimmed(s, clean) for s in blank], dark


def _trimmed(span: Span, clean: list[Span]) -> Span:
    """``span`` from its first to its last clean black picture, if it has any."""
    inside = [(a, b) for a, b in clean if a < span[1] and b > span[0]]
    return (max(span[0], inside[0][0]), min(span[1], inside[-1][1])) if inside else span


def fill_gap(tools: Tools, info: MediaInfo, start: float, end: float,
             kind: Literal["OP", "ED"]) -> Span:
    """``start`` and ``end`` moved outwards to the edge of the black, else of the silence,
    next to them, if there is any; never inwards. Raises ``FfmpegError`` if the file cannot
    be read."""
    inside = min(INSIDE, (end - start) / 2)

    lo, hi = max(0.0, start - REACH), start + inside
    blank, dark = _black(tools, info, lo, hi)

    def black_before(t: float) -> float | None:
        near = [a for a, b in blank if b >= t - SEARCH and a <= t + inside]
        if kind == "ED":  # also before the credits that came up on the black
            for a, b in dark:
                if b >= t - SEARCH and a <= t + inside:
                    near += [x for x, y in blank if y > a and x < b]
        return min(near, default=None)

    new_start = black_before(start)
    if new_start is None:
        silence = quiet_reach(_levels(tools, info, lo, hi)[::-1]) * HOP
        new_start = hi - silence if silence else start
        if new_start < start:
            before = black_before(new_start)
            new_start = new_start if before is None else min(new_start, before)
    new_start = min(start, new_start if new_start >= 2 * HOP else 0.0)

    lo, hi = end - inside, min(info.duration, end + REACH)
    blank, _dark = _black(tools, info, lo, hi)

    def black_after(t: float) -> float | None:
        return max((b for a, b in blank if a <= t + SEARCH and b >= t - inside), default=None)

    new_end = black_after(end)
    if new_end is None:
        silence = quiet_reach(_levels(tools, info, lo, hi)) * HOP
        new_end = lo + silence if silence else end
        if new_end > end:
            after = black_after(new_end)
            new_end = new_end if after is None else max(new_end, after)
    new_end = max(end, new_end if new_end <= info.duration - 2 * HOP else info.duration)
    return new_start, new_end
