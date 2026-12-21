"""Video and audio cutting: frame-exact smart cut, full re-encode and keyframe-snapped copy.

All cut functions take KEEP intervals (source seconds) and write a single output file.
Every intermediate file lives in a private temp dir under ``workdir`` that is removed
on success and on error; the final file is written there first and moved to ``out``.
"""
from __future__ import annotations

import bisect
import functools
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal

from .media import FfmpegError, MediaInfo, Tools, probe, run
from .timeline import Interval

Mode = Literal["smart", "reencode", "keyframe"]
Report = Callable[[float], None]  # called with 0.0 to 1.0

SMART_ENCODERS: dict[str, tuple[str, list[str]]] = {
    "h264": ("libx264", ["-crf", "14", "-preset", "slow"]),
    "hevc": ("libx265", ["-crf", "16", "-preset", "slow", "-x265-params", "repeat-headers=1:log-level=error"]),
    "av1": ("libsvtav1", ["-crf", "20", "-preset", "5"]),
}
_FALLBACK_ENCODER: tuple[str, list[str]] = ("libx264", ["-crf", "16"])

DURATION_TOLERANCE = 0.1
PIECES_SHARE = 0.8  # of a smart cut's time; the rest is checking the result
CHECK_AROUND = 10.0  # s decoded on each side of a piece's edge to check a smart cut
READ_PAST = 10.0  # s read past the end of a copied piece, for sources that store the audio ahead
_EPS = 0.0005  # half a millisecond: frame-selection guard against float/ms rounding
_NUDGE = 1e-5  # keeps concat seek targets at/after the intended keyframe despite rounding


class SmartCutError(Exception):
    pass


def _part_of(report: Report | None, lo: float, hi: float, seconds: float = 1.0) -> Report | None:
    """A callback for one step of a job: takes 0 to ``seconds``, reports ``lo`` to ``hi``."""
    if report is None:
        return None
    return lambda done: report(lo + (hi - lo) * min(1.0, max(0.0, done / max(seconds, 1e-6))))


# ---------------------------------------------------------------- concat lists

def _quote(path: Path) -> str:
    return "'" + Path(path).as_posix().replace("'", "'\\''") + "'"


def _concat_text(entries: list[tuple[Path, float | None, float | None, float | None]]) -> str:
    lines = ["ffconcat version 1.0"]
    for path, inpoint, outpoint, duration in entries:
        lines.append(f"file {_quote(path)}")
        if inpoint is not None:
            lines.append(f"inpoint {inpoint:.6f}")
        if outpoint is not None:
            lines.append(f"outpoint {outpoint:.6f}")
        if duration is not None:
            lines.append(f"duration {duration:.6f}")
    return "\n".join(lines) + "\n"


def concat_list(entries: list[tuple[Path, float | None, float | None]]) -> str:
    """Concat-demuxer script: one ``file '...'`` per entry plus optional inpoint/outpoint."""
    return _concat_text([(p, i, o, None) for p, i, o in entries])


def _write_list(work: Path, name: str, entries) -> Path:
    lst = work / name
    lst.write_text(_concat_text(entries), encoding="utf-8")
    return lst


# ---------------------------------------------------------------- probing helpers

@dataclass(frozen=True)
class _Packet:
    pts: float
    dts: float
    key: bool


def _video_packets(tools: Tools, path: Path) -> list[_Packet]:
    """First video stream's packets in decode order (cached per file version)."""
    path = Path(path)
    st = path.stat()
    return list(_video_packets_cached(tools, str(path), st.st_mtime_ns, st.st_size))


@functools.lru_cache(maxsize=8)
def _video_packets_cached(tools: Tools, path: str, _mtime: int, _size: int) -> tuple[_Packet, ...]:
    out = run([
        tools.ffprobe, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "packet=pts_time,dts_time,flags", "-of", "csv=p=0", str(path),
    ]).stdout.decode("utf-8", "replace")
    pkts = []
    for line in out.splitlines():
        parts = line.strip().split(",")
        if len(parts) < 3:
            continue
        try:
            pts = float(parts[0])
        except ValueError:
            continue
        try:
            dts = float(parts[1])
        except ValueError:
            dts = pts
        pkts.append(_Packet(pts, dts, "K" in parts[2]))
    return tuple(pkts)


def _stream_field(tools: Tools, path: Path, field: str, select: str = "v:0") -> str:
    out = run([
        tools.ffprobe, "-v", "error", "-select_streams", select,
        "-show_entries", f"stream={field}", "-of", "default=nw=1:nk=1", str(path),
    ]).stdout.decode("utf-8", "replace").split()
    return out[0] if out else ""


def _start_time(tools: Tools, path: Path) -> float:
    try:
        return float(_stream_field(tools, path, "start_time"))
    except ValueError:
        return 0.0


def _first_video(info: MediaInfo):
    v = info.video()
    if v is None:
        raise SmartCutError(f"{info.path.name}: no video stream")
    return v


# ---------------------------------------------------------------- piece builders

def _encode_piece(tools: Tools, src: Path, s: float, e: float, encoder: tuple[str, list[str]],
                  pix_fmt: str, out: Path, report: Report | None = None) -> None:
    """Re-encode source frames with pts in [s, e) into ``out`` (timestamps start near 0)."""
    codec, args = encoder
    cmd = [
        tools.ffmpeg, "-v", "error", "-nostdin", "-y",
        "-copyts", "-ss", f"{max(0.0, s - _EPS):.6f}", "-i", str(src),
        "-map", "0:v:0",
        "-vf", f"trim=start={s - _EPS:.6f}:end={e - _EPS:.6f},setpts=PTS-STARTPTS",
        "-c:v", codec, *args,
    ]
    if pix_fmt:
        cmd += ["-pix_fmt", pix_fmt]
    cmd += ["-fps_mode", "passthrough", "-an", "-sn", "-dn", "-map_metadata", "-1",
            "-map_chapters", "-1", str(out)]
    run(cmd, progress=_part_of(report, 0.0, 1.0, e - s))


def _copy_piece(tools: Tools, src: Path, codec: str, k1: float, out_dts: float | None,
                packets: int | None, work: Path, out: Path, report: Report | None = None) -> None:
    """Stream-copy ``packets`` packets in decode order from keyframe ``k1`` on, which is up to
    (not incl.) dts ``out_dts``; both None for everything to the end of the file.

    Leading pictures that follow ``k1`` in decode order but display before it (open GOP)
    are dropped; parameter sets are repeated in-band so the piece survives being joined
    with differently-configured encoded pieces.
    """
    # Seek target nudged up so 6-decimal rounding can never land on the previous keyframe.
    # The outpoint only ends the reading: a packet of any track that is past it ends the
    # whole file, so where the audio is stored ahead of the video it would cost the last
    # frames. Counting the packets is what ends the piece.
    lst = _write_list(work, f"{out.stem}.txt", [(src, k1 + _NUDGE, None if out_dts is None else out_dts + READ_PAST, None)])
    bsfs = []
    if codec in ("h264", "hevc"):
        bsfs.append(f"{codec}_mp4toannexb")
    # The first packet is K1; ffmpeg may already have shifted timestamps, so compare
    # against it rather than against zero.
    past_end = "" if packets is None else f"+gte(n\\,{packets})"
    bsfs.append(f"noise=drop=lt(pts\\,startpts){past_end}")
    run([
        tools.ffmpeg, "-v", "error", "-nostdin", "-y",
        "-f", "concat", "-safe", "0", "-i", str(lst),
        "-map", "0:v:0", "-c", "copy", "-bsf:v", ",".join(bsfs),
        "-map_metadata", "-1", "-map_chapters", "-1", str(out),
    ], progress=report)


def _join(tools: Tools, entries, work: Path, out: Path, maps: list[str],
          report: Report | None = None) -> None:
    """``report`` here and in ``_copy_piece`` gets the seconds written."""
    lst = _write_list(work, "join.txt", entries)
    run([
        tools.ffmpeg, "-v", "error", "-nostdin", "-y",
        "-f", "concat", "-safe", "0", "-i", str(lst),
        *maps, "-c", "copy", "-map_metadata", "-1", "-map_chapters", "-1", str(out),
    ], progress=report)


# ---------------------------------------------------------------- smart cut plan

@dataclass(frozen=True)
class _Piece:
    kind: Literal["encode", "copy"]
    start: float          # first displayed source pts
    end: float            # display end (exclusive) in source time
    k1: float = 0.0       # copy: keyframe to start from
    out_dts: float = 0.0  # copy: decode-order end (dts of the next keyframe)
    packets: int = 0      # copy: how many from the one keyframe to the other


def _frame_end(pts_sorted: list[float], last: float, fps: float | None) -> float:
    i = bisect.bisect_right(pts_sorted, last + _EPS)
    if i < len(pts_sorted):
        return pts_sorted[i]
    if fps:
        return last + 1.0 / fps
    if len(pts_sorted) >= 2:
        return last + (pts_sorted[-1] - pts_sorted[-2])
    return last + 0.04


def _plan_interval(pkts: list[_Packet], pts_sorted: list[float], a: float, b: float,
                   fps: float | None) -> list[_Piece]:
    lo = bisect.bisect_left(pts_sorted, a - _EPS)
    hi = bisect.bisect_left(pts_sorted, b - _EPS)
    if hi <= lo:
        return []
    f0, fl = pts_sorted[lo], pts_sorted[hi - 1]
    end = _frame_end(pts_sorted, fl, fps)

    keys = [(i, p) for i, p in enumerate(pkts) if p.key]
    k1 = next(((i, p) for i, p in keys if p.pts >= f0 - _EPS), None)
    k2 = next(((i, p) for i, p in reversed(keys) if p.pts <= b + _EPS and p.pts < end - _EPS), None)
    if k1 is None or k2 is None or k1[1].pts >= k2[1].pts - _EPS:
        return [_Piece("encode", f0, end)]

    i1, p1 = k1
    i2, p2 = k2
    # Display end of the copied run: the earliest pts at/after K2 in decode order
    # (K2 itself, or its leading pictures in an open GOP).
    m_end = min(p.pts for p in pkts[i2:])
    kept = [p.pts for p in pkts[i1:i2] if p.pts >= p1.pts - _EPS]
    if not kept or max(kept) >= m_end - _EPS or min(kept) < p1.pts - _EPS:
        raise SmartCutError(f"cannot stream-copy between keyframes {p1.pts:.3f} and {p2.pts:.3f}")
    pieces = []
    if f0 < p1.pts - _EPS:
        pieces.append(_Piece("encode", f0, p1.pts))
    pieces.append(_Piece("copy", p1.pts, m_end, k1=p1.pts, out_dts=p2.dts, packets=i2 - i1))
    if m_end < end - _EPS:
        pieces.append(_Piece("encode", m_end, end))
    return pieces


def _smart(tools: Tools, info: MediaInfo, keep: list[Interval], work: Path, out: Path,
           report: Report | None = None) -> list[_Piece]:
    """Write the cut video and return the pieces it was joined from."""
    v = _first_video(info)
    codec, args = SMART_ENCODERS[v.codec]
    # The joined stream inherits the reorder delay (has_b_frames) of its first piece.
    # Encoded pieces must not reorder deeper than the source, or dts goes
    # non-monotonic wherever a copied piece comes first.
    try:
        reorder = int(_stream_field(tools, info.path, "has_b_frames"))
    except ValueError:
        reorder = 0
    if reorder < 2:
        args = [*args, "-bf", str(reorder)]
    encoder = (codec, args)
    pix_fmt = _stream_field(tools, info.path, "pix_fmt")
    pkts = _video_packets(tools, info.path)
    pts_sorted = sorted(p.pts for p in pkts)

    pieces = [(f"piece_{n:03d}_{m}.mkv", piece) for n, (a, b) in enumerate(keep)
              for m, piece in enumerate(_plan_interval(pkts, pts_sorted, float(a), float(b), info.fps))]
    entries = []
    steps = len(pieces) + 1  # the join counts as one
    for i, (name, piece) in enumerate(pieces):
        path = work / name
        if piece.kind == "encode":
            _encode_piece(tools, info.path, piece.start, piece.end, encoder, pix_fmt, path,
                          _part_of(report, i / steps, (i + 1) / steps))
        else:
            _copy_piece(tools, info.path, v.codec, piece.k1, piece.out_dts, piece.packets, work, path,
                        _part_of(report, i / steps, (i + 1) / steps, piece.end - piece.start))
        st = _start_time(tools, path)
        entries.append((path, st, st + (piece.end - piece.start), None))
        if report:
            report((i + 1) / steps)
    if not entries:
        raise SmartCutError("nothing to keep")
    _join(tools, entries, work, out, ["-map", "0:v:0"],
          _part_of(report, 1 - 1 / steps, 1.0, sum(p.end - p.start for _, p in pieces)))
    return [piece for _, piece in pieces]


def snap_to_frames(tools: Tools, info: MediaInfo, keep: list[Interval]) -> list[Interval]:
    """Snap KEEP intervals to the first video stream's frame grid.

    Each ``(a, b)`` becomes ``(first frame pts >= a, display end of the last frame with
    pts < b)``, which is exactly what the video cut keeps. Audio, subtitles and chapters
    must be cut/retimed with these same intervals so they stay in sync with the video.
    Intervals containing no frame are dropped. Without a video stream ``keep`` is
    returned unchanged (minus empty intervals).
    """
    if info.video() is None:
        return [(float(a), float(b)) for a, b in keep if b > a]
    pts_sorted = sorted(p.pts for p in _video_packets(tools, info.path))
    snapped: list[Interval] = []
    for a, b in keep:
        lo = bisect.bisect_left(pts_sorted, a - _EPS)
        hi = bisect.bisect_left(pts_sorted, b - _EPS)
        if hi > lo:
            snapped.append((pts_sorted[lo], _frame_end(pts_sorted, pts_sorted[hi - 1], info.fps)))
    return snapped


# ---------------------------------------------------------------- checking a smart cut

def _frame_count(tools: Tools, info: MediaInfo, keep: list[Interval]) -> int:
    """How many of the source's frames are in ``keep``."""
    pts = sorted(p.pts for p in _video_packets(tools, info.path))
    return sum(bisect.bisect_left(pts, b - _EPS) - bisect.bisect_left(pts, a - _EPS) for a, b in keep)


def _check_windows(pieces: list[_Piece]) -> list[Interval]:
    """What to decode of the joined video (its own seconds): the re-encoded pieces and
    ``CHECK_AROUND`` on each side of every piece's edges. The rest is the source's own
    packets."""
    total = sum(p.end - p.start for p in pieces)
    spans, t = [], 0.0
    for p in pieces:
        end = t + (p.end - p.start)
        spans += [(t, end)] if p.kind == "encode" else [(t, t), (end, end)]
        t = end
    windows: list[Interval] = []
    for a, b in spans:  # in order, and so are their starts
        a, b = max(0.0, a - CHECK_AROUND), min(total, b + CHECK_AROUND)
        if windows and a <= windows[-1][1]:
            windows[-1] = (windows[-1][0], max(windows[-1][1], b))
        else:
            windows.append((a, b))
    return windows


def _decode(tools: Tools, path: Path, window: Interval | None = None,
            progress: Report | None = None) -> tuple[int, str]:
    """Decode ``window`` of a video, or all of it: how many frames came out, and the errors.
    The count is only known without ``progress``, which takes over ffmpeg's output."""
    cmd = [tools.ffmpeg, "-v", "error", "-nostdin"]
    if progress is None:
        cmd += ["-progress", "pipe:1", "-nostats"]
    if window is not None:
        cmd += ["-ss", f"{window[0]:.6f}", "-t", f"{window[1] - window[0]:.6f}"]
    proc = run([*cmd, "-i", str(path), "-map", "0:v:0", "-fps_mode", "passthrough", "-f", "null", "-"],
               progress=progress)
    counts = [line[6:].strip() for line in proc.stdout.splitlines() if line.startswith(b"frame=")]
    return int(counts[-1]) if counts else 0, proc.stderr.decode("utf-8", "replace").strip()


def _validate(tools: Tools, path: Path, expected: float, frames: int, windows: list[Interval],
              report: Report | None = None) -> None:
    """Raise ``SmartCutError`` unless ``path`` is ``expected`` seconds and ``frames`` frames
    long and decodes without errors in ``windows``."""
    got = probe(tools, path).duration
    if abs(got - expected) > DURATION_TOLERANCE:
        raise SmartCutError(f"duration {got:.3f}s, expected {expected:.3f}s")
    pts = sorted(p.pts for p in _video_packets(tools, path))
    if len(pts) != frames:
        raise SmartCutError(f"{len(pts)} frames, expected {frames}")
    whole = sum(b - a for a, b in windows)
    done = 0.0
    for a, b in windows:
        there = bisect.bisect_left(pts, b) - bisect.bisect_left(pts, a)
        try:
            seen, err = _decode(tools, path, (a, b))
        except FfmpegError as e:
            seen, err = 0, e.stderr
        if err or seen < there - 2:  # the window's edges may round to a frame less
            # Starting in the middle can itself cause errors (references to frames before
            # it), so only decoding from the beginning tells.
            _, err = _decode(tools, path, None, _part_of(report, done / whole, 1.0, expected))
            if err:
                raise SmartCutError(f"decode check failed: {err[-500:]}")
            break
        done += b - a
        if report:
            report(done / whole)
    if report:
        report(1.0)


# ---------------------------------------------------------------- fallbacks

def _reencode(tools: Tools, info: MediaInfo, keep: list[Interval], out: Path,
              report: Report | None = None) -> None:
    v = _first_video(info)
    codec, args = SMART_ENCODERS.get(v.codec, _FALLBACK_ENCODER)
    parts = []
    for n, (a, b) in enumerate(keep):
        parts.append(f"[0:v:0]trim=start={a - _EPS:.6f}:end={b - _EPS:.6f},setpts=PTS-STARTPTS[v{n}]")
    graph = ";".join(parts) + ";" + "".join(f"[v{n}]" for n in range(len(keep)))
    graph += f"concat=n={len(keep)}:v=1:a=0[v]"
    run([
        tools.ffmpeg, "-v", "error", "-nostdin", "-y", "-i", str(info.path),
        "-filter_complex", graph, "-map", "[v]", "-c:v", codec, *args,
        "-an", "-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1", str(out),
    ], progress=_part_of(report, 0.0, 1.0, sum(b - a for a, b in keep)))


def _keyframe_plan(tools: Tools, info: MediaInfo,
                   keep: list[Interval]) -> list[tuple[_Packet, _Packet | None]]:
    """Snap each (frame-snapped) interval to the nearest keyframes.

    Returns ``(start keyframe, end keyframe or None for end of file)`` pairs, merged so
    no GOP is kept twice when neighbouring intervals snap onto the same keyframes.
    """
    _first_video(info)
    pkts = _video_packets(tools, info.path)
    keys = [p for p in pkts if p.key]
    if not keys:
        raise FfmpegError([tools.ffprobe], "no keyframes found")
    plan: list[tuple[_Packet, _Packet | None]] = []
    for a, b in keep:
        start = min(keys, key=lambda p: abs(p.pts - a))
        later = [p for p in keys if p.pts > start.pts]
        end = min(later, key=lambda p: abs(p.pts - b)) if later else None
        if end is not None and abs(b - info.duration) < abs(b - end.pts):
            end = None
        if plan:
            prev_start, prev_end = plan[-1]
            if prev_end is None:
                break
            if start.pts <= prev_end.pts + _EPS:
                if end is not None and end.pts <= prev_end.pts + _EPS:
                    continue
                plan[-1] = (prev_start, end)
                continue
        plan.append((start, end))
    return plan


def keyframe_intervals(tools: Tools, info: MediaInfo, keep: list[Interval]) -> list[Interval]:
    """KEEP intervals as keyframe mode actually keeps them (source seconds).

    ``keep`` is first snapped to the frame grid, exactly as ``cut_video`` does. In
    keyframe mode audio (``cut_audio``), subtitles and chapters must use these
    intervals, or they drift from the video by up to a GOP per cut.
    """
    plan = _keyframe_plan(tools, info, snap_to_frames(tools, info, keep))
    return [(s.pts, e.pts if e is not None else info.duration) for s, e in plan]


def _keyframe(tools: Tools, info: MediaInfo, keep: list[Interval], work: Path, out: Path,
              report: Report | None = None) -> None:
    """Snap each interval to the nearest keyframes and stream-copy whole GOPs."""
    pkts = _video_packets(tools, info.path)
    plan = _keyframe_plan(tools, info, keep)
    steps = len(plan) + 1  # the join counts as one
    entries, total = [], 0.0
    for i, (start, end) in enumerate(plan):
        path = work / f"piece_{i:03d}.mkv"
        seconds = max((info.duration if end is None else end.pts) - start.pts, 0.0)
        count = None if end is None else pkts.index(end) - pkts.index(start)
        _copy_piece(tools, info.path, _first_video(info).codec, start.pts, end and end.dts, count, work,
                    path, _part_of(report, i / steps, (i + 1) / steps, seconds))
        st = _start_time(tools, path)
        entries.append((path, st, None if end is None else st + seconds, None))
        total += seconds
    _join(tools, entries, work, out, ["-map", "0:v:0"], _part_of(report, 1 - 1 / steps, 1.0, total))


# ---------------------------------------------------------------- public API

def _finish(tmp_out: Path, out: Path) -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(tmp_out), str(out))
    return out


def cut_video(tools: Tools, info: MediaInfo, keep: list[Interval], out: Path, mode: Mode,
              workdir: Path, report: Report | None = None) -> Path:
    """Write the first video stream, restricted to ``keep``, to ``out`` (.mkv).

    ``report`` may raise to stop the work; the temporary files are then removed."""
    if mode == "smart":
        v = _first_video(info)
        if v.codec not in SMART_ENCODERS:
            raise SmartCutError(f"smart cut does not support {v.codec or 'unknown'} video")
    elif mode not in ("reencode", "keyframe"):
        raise ValueError(f"unknown mode {mode!r}")
    try:
        keep = snap_to_frames(tools, info, keep)
    except FfmpegError as e:
        if mode == "smart":
            raise SmartCutError(str(e)) from e
        raise
    if not keep:
        raise SmartCutError("nothing to keep") if mode == "smart" else ValueError("nothing to keep")
    expected = sum(b - a for a, b in keep)
    try:
        Path(workdir).mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix="oped_cut_", dir=workdir))
    except OSError as e:
        if mode == "smart":
            raise SmartCutError(f"cannot create work dir: {e}") from e
        raise
    try:
        tmp_out = work / "video.mkv"
        if mode == "smart":
            try:
                pieces = _smart(tools, info, keep, work, tmp_out, _part_of(report, 0.0, PIECES_SHARE))
                _validate(tools, tmp_out, expected, _frame_count(tools, info, keep),
                          _check_windows(pieces), _part_of(report, PIECES_SHARE, 1.0))
            except FfmpegError as e:
                raise SmartCutError(str(e)) from e
        elif mode == "reencode":
            _reencode(tools, info, keep, tmp_out, report)
        else:
            _keyframe(tools, info, keep, work, tmp_out, report)
        return _finish(tmp_out, out)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def cut_audio(tools: Tools, info: MediaInfo, keep: list[Interval], out: Path, workdir: Path,
              report: Report | None = None) -> Path:
    """Write all audio streams, stream-copied and restricted to ``keep``, to ``out`` (.mka).

    The concat demuxer seeks on the video stream, so ``inpoint`` on the source would
    start audio at the previous video keyframe. Each interval is therefore first
    extracted audio-only (output-side ``-ss``/``-to`` drops packets outside it), and the
    pieces are joined with the concat demuxer. Intervals are first snapped to the video
    frame grid (``snap_to_frames``) so audio and video cut at the same instants.
    ``report`` may raise to stop the work, as in ``cut_video``.
    """
    keep = snap_to_frames(tools, info, keep)
    if not keep:
        raise ValueError("nothing to keep")
    Path(workdir).mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="oped_cut_", dir=workdir))
    try:
        entries = []
        steps = len(keep) + 1  # the join counts as one
        for n, (a, b) in enumerate(keep):
            piece = work / f"audio_{n:03d}.mka"
            run([
                tools.ffmpeg, "-v", "error", "-nostdin", "-y",
                "-copyts", "-ss", f"{max(0.0, a - 1.0):.6f}", "-i", str(info.path),
                "-ss", f"{a:.6f}", "-to", f"{b:.6f}",
                "-map", "0:a", "-c", "copy", "-map_metadata", "-1", "-map_chapters", "-1",
                str(piece),
            ], progress=_part_of(report, n / steps, (n + 1) / steps, b))  # source time: -copyts
            entries.append((piece, 0.0, float(b - a), None))
        tmp_out = work / "audio.mka"
        _join(tools, entries, work, tmp_out, ["-map", "0:a"],
              _part_of(report, 1 - 1 / steps, 1.0, sum(b - a for a, b in keep)))
        return _finish(tmp_out, out)
    finally:
        shutil.rmtree(work, ignore_errors=True)
