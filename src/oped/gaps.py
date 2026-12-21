"""Extend a cut over the gap around it: to the edge of the blank picture, or of the silence.

Matching finds the music, but an OP/ED begins where the picture goes black before it, often
seconds earlier, and ends where the black after it ends. ``fill_gap`` moves each end of a cut
outwards to there. Where the picture does not go blank, the silence next to the cut decides.

*Blank* is a picture with nothing on it, all black or all white; white that turns into black
is one gap. *Dark* is black that also allows a little that is bright, such as credits; but
stars or a title on black look the same. So only blank counts, except that an ending is
followed back over its credits (dark) to the first blank picture before them. A scene fading
in or out still shows a few bright dots in the blank picture's outermost frames; those frames
are left to the scene.

A *card* is white with a little text on it, like a last credit. A cut that ends within one is
extended to the card's end first; one that only comes after the cut may be the episode's title.
"""
from __future__ import annotations

import re
from typing import Literal

import numpy as np

from .fingerprint import SAMPLE_RATE, Check
from .media import MediaInfo, Tools, run

Span = tuple[float, float]

HOP = 0.05            # s per level
SILENCE_DB = -50.0    # at or below this counts as silence (0 dB is full scale)
MIN_SILENCE = 0.15    # s; shorter is a gap between two notes
SEARCH = 1.5          # s outside the end of a cut within which a gap must begin
INSIDE = 1.0          # s; the search begins this far inside the cut, whose ends may be a bit off
REACH = 15.0          # s; the furthest an end moves
BLANK, DARK, CLEAN = 0.999, 0.97, 1.0  # share of the picture that must be black (or white)
CARD = 0.95           # share that must be white with a text on it
BLACK_LEVEL, WHITE_LEVEL = 0.05, 0.1  # how far from full black, or white, a pixel may be
CARD_MIN = 0.25       # s of a card that must be in the cut for the card to belong to it
TOUCHING = 0.1        # s between two blank pictures that are one gap
TURNING = 0.5         # s that white may take to turn into black, or black into white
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


def _levels(tools: Tools, info: MediaInfo, start: float, end: float,
            check: Check | None) -> np.ndarray:
    """dB per HOP of the main audio track, from ``start`` to ``end``."""
    stream = info.primary_audio()
    if stream is None or end - start < HOP:
        return np.zeros(0)
    data = run([
        tools.ffmpeg, "-v", "error", "-nostdin", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}",
        "-i", str(info.path), "-map", f"0:{stream.index}", "-ac", "1", "-ar", str(SAMPLE_RATE),
        "-f", "f32le", "-",
    ], check=check).stdout
    n = round(SAMPLE_RATE * HOP)
    pcm = np.frombuffer(data[:len(data) // (4 * n) * (4 * n)], dtype="<f4").reshape(-1, n)
    return 20 * np.log10(np.sqrt((pcm.astype(np.float64) ** 2).mean(axis=1)) + _FLOOR)


def _blank(tools: Tools, info: MediaInfo, start: float, end: float,
           check: Check | None) -> tuple[list[Span], list[Span], list[Span]]:
    """When the picture is blank, dark, and a card, between ``start`` and ``end``."""
    if info.video() is None or end - start < HOP:
        return [], [], []

    def detect(level: float, share: float) -> str:
        return f"blackdetect=d=0.1:pix_th={level}:pic_th={share}"

    filters = [detect(BLACK_LEVEL, BLANK), detect(BLACK_LEVEL, CLEAN), detect(BLACK_LEVEL, DARK),
               "negate", detect(WHITE_LEVEL, BLANK), detect(WHITE_LEVEL, CLEAN),
               detect(WHITE_LEVEL, CARD)]
    err = run([
        tools.ffmpeg, "-v", "info", "-nostdin", "-nostats", "-copyts", "-ss", f"{start:.3f}",
        "-to", f"{end:.3f}", "-i", str(info.path), "-map", "0:v:0", "-vf", ",".join(filters),
        "-f", "null", "-",
    ], check=check).stderr.decode("utf-8", "replace")
    found: list[list[Span]] = [[] for _ in filters]  # ffmpeg numbers the filters in its log
    for which, a, b in re.findall(
            r"blackdetect_(\d+)\b.*?black_start:([\d.]+) black_end:([\d.]+)", err):
        found[int(which)].append((float(a), float(b)))
    black, black_clean, dark, _negate, white, white_clean, cards = found
    spans = sorted([(*_trimmed(s, black_clean), "black") for s in black]
                   + [(*_trimmed(s, white_clean), "white") for s in white])
    gaps: list[Span] = []
    last = ""
    for a, b, color in spans:
        if gaps and a - gaps[-1][1] <= (TOUCHING if color == last else TURNING):
            gaps[-1] = (gaps[-1][0], max(b, gaps[-1][1]))
        else:
            gaps.append((a, b))
        last = color
    return gaps, dark, cards


def _trimmed(span: Span, clean: list[Span]) -> Span:
    """``span`` from its first to its last clean picture, if it has any."""
    inside = [(a, b) for a, b in clean if a < span[1] and b > span[0]]
    return (max(span[0], inside[0][0]), min(span[1], inside[-1][1])) if inside else span


def fill_gap(tools: Tools, info: MediaInfo, start: float, end: float,
             kind: Literal["OP", "ED"], check: Check | None = None) -> Span:
    """``start`` and ``end`` moved outwards to the edge of the blank picture, else the silence,
    next to them, if there is any; never inwards. Raises ``FfmpegError`` if the file cannot
    be read."""
    inside = min(INSIDE, (end - start) / 2)

    lo, hi = max(0.0, start - REACH), start + inside
    blank, dark, cards = _blank(tools, info, lo, hi, check)

    def blank_before(t: float) -> float | None:
        # the nearest one; one that begins inside the cut only says that it is there already
        near = [(a < t, b, a) for a, b in blank if b >= t - SEARCH and a <= t + inside]
        found = [max(near)[2]] if near else []
        if kind == "ED":  # also before the credits that came up on the black
            for a, b in dark:
                if b >= t - SEARCH and a <= t + inside:
                    found += [x for x, y in blank if y > a and x < b]
        return min(found, default=None)

    card = next((a for a, b in cards if a < start and b > start + CARD_MIN), start)
    new_start = blank_before(card)
    if new_start is None and card < start:
        new_start = card
    if new_start is None:
        silence = quiet_reach(_levels(tools, info, lo, hi, check)[::-1]) * HOP
        new_start = hi - silence if silence else start
        if new_start < start:
            before = blank_before(new_start)
            new_start = new_start if before is None else min(new_start, before)
    new_start = min(start, new_start if new_start >= 2 * HOP else 0.0)

    lo, hi = end - inside, min(info.duration, end + REACH)
    blank, _dark, cards = _blank(tools, info, lo, hi, check)

    def blank_after(t: float) -> float | None:
        near = [(b <= t, a, b) for a, b in blank if a <= t + SEARCH and b >= t - inside]
        return min(near)[2] if near else None

    card = next((b for a, b in cards if b > end and a < end - CARD_MIN), end)
    new_end = blank_after(card)
    if new_end is None and card > end:
        new_end = card
    if new_end is None:
        silence = quiet_reach(_levels(tools, info, lo, hi, check)) * HOP
        new_end = lo + silence if silence else end
        if new_end > end:
            after = blank_after(new_end)
            new_end = new_end if after is None else max(new_end, after)
    new_end = max(end, new_end if new_end <= info.duration - 2 * HOP else info.duration)
    return new_start, new_end
