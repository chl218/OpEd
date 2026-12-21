"""Episode and season export: cut, retime, final mux into ``<Season> (trimmed)/``.

Every output is written under a temporary name (``<out>.part`` or a file in a private
work dir inside the output folder) and moved onto its final name with ``os.replace``
only once complete, so a half-written file never carries the final name.
"""
from __future__ import annotations

import math
import mimetypes
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal, Sequence

import av
import pysubs2

from .cutter import Mode, SmartCutError, cut_audio, cut_video, keyframe_intervals, snap_to_frames
from .discovery import EpisodeFiles, Season
from .media import FfmpegError, MediaInfo, StreamInfo, Tools, probe, run
from .project import Project
from .subs import retime_embedded_subs, retime_sidecar, write_ffmetadata
from .timeline import Interval, TimeMap, complement, keep_intervals, merge_cuts

Status = Literal["trimmed", "copied", "failed", "needs_fallback"]

# ffmpeg muxer per output extension (the ``.part`` suffix hides it from ffmpeg).
_FORMATS = {".mkv": "matroska", ".mka": "matroska", ".webm": "webm",
            ".mp4": "mp4", ".m4v": "mp4", ".mov": "mov"}
CLIPS_FOLDER = "OP and ED"  # inside the output folder: at its top they would pass for episodes
_FASTSTART = {"mp4", "mov"}
_PIC_MIME = {"png": "image/png", "mjpeg": "image/jpeg", "bmp": "image/bmp", "webp": "image/webp",
             "gif": "image/gif"}
_STREAM_TAGS = ("language", "title")
_DISPOSITIONS = ("default", "dub", "original", "comment", "lyrics", "karaoke", "forced",
                 "hearing_impaired", "visual_impaired", "captions", "descriptions", "attached_pic")


@dataclass
class EpisodeResult:
    file: str
    status: Status
    mode: Mode | None = None
    message: str = ""
    clip: bool = False  # an OP/ED on its own; ``file`` is then ``clip_file``


@dataclass(frozen=True)
class Clip:
    """An opening or ending to export as its own video."""
    label: str
    video: str  # file name of the episode it is taken from
    start: float
    end: float


class OutputFolderError(ValueError):
    """The season folder has no place for a sibling ``<name> (trimmed)`` folder."""


def output_folder(season_folder: Path) -> Path:
    season_folder = Path(season_folder)
    if not season_folder.name:
        raise OutputFolderError(
            f"Cannot export from a drive root ({season_folder}): the trimmed copies go to a "
            "sibling folder '<season folder> (trimmed)', and a drive root has none. Move the "
            "episodes into a folder and open that folder.")
    return season_folder.with_name(season_folder.name + " (trimmed)")


def _out_path(path: Path, season_folder: Path, out_dir: Path) -> Path:
    return Path(out_dir) / Path(path).relative_to(season_folder)


def op_ed_clips(project: Project, names: list[str]) -> list[Clip]:
    """Every OP and ED once, from its approved cuts in the episodes ``names``: the one that
    is the reference if possible, else the best match."""
    clips: list[Clip] = []
    for ref in project.references:
        found = [(n, c) for n in names if n in project.episodes for c in project.episodes[n].cuts
                 if c.status == "approved" and c.reference_id == ref.id]
        if not found:
            continue
        name, cut = max(found, key=lambda nc: (nc[0] == ref.episode, nc[1].confidence or 0.0))
        taken, label, n = {c.label for c in clips}, ref.label, 2
        while label in taken:
            label, n = f"{ref.label} ({n})", n + 1
        clips.append(Clip(label, name, cut.start, cut.end))
    return clips


def clip_file(season: Season, clip: Clip) -> str:
    """Where a clip goes, relative to the output folder, with ``/``."""
    label = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", clip.label)
    return f"{CLIPS_FOLDER}/{Path(season.folder).name} - {label}{Path(clip.video).suffix}"


def existing_outputs(season: Season, files: list[str], clips: Sequence[Clip] = ()) -> list[Path]:
    """Output paths (videos + sidecars, clips) that already exist."""
    out_dir = output_folder(season.folder)
    wanted = set(files)
    found = []
    for ep in season.episodes:
        if ep.video.name not in wanted:
            continue
        for p in [ep.video, *ep.sidecars]:
            o = _out_path(p, season.folder, out_dir)
            if o.exists():
                found.append(o)
    return found + [p for c in clips if (p := out_dir / clip_file(season, c)).exists()]


# ---------------------------------------------------------------- helpers

def _part(path: Path) -> Path:
    return path.with_name(path.name + ".part")


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def _copy_atomic(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = _part(dst)
    try:
        shutil.copy2(src, part)
        os.replace(part, dst)
    finally:
        _unlink(part)


def _stream_args(n: int, s: StreamInfo) -> list[str]:
    args = []
    for key in _STREAM_TAGS:
        if s.tags.get(key):
            args += [f"-metadata:s:{n}", f"{key}={s.tags[key]}"]
    flags = [d for d in _DISPOSITIONS if s.disposition.get(d)]
    args += [f"-disposition:{n}", "+".join(flags) if flags else "0"]
    return args


def _final_keep(tools: Tools, info: MediaInfo, cuts: list[Interval], mode: Mode) -> list[Interval]:
    """The source intervals the cut video actually keeps (frame grid, or keyframes)."""
    keep = keep_intervals(merge_cuts(cuts, info.duration), info.duration)
    if mode == "keyframe" and keep:
        return keyframe_intervals(tools, info, keep)
    return snap_to_frames(tools, info, keep)


def _time_map(info: MediaInfo, keep: list[Interval]) -> TimeMap:
    """TimeMap whose cuts are exactly the gaps between the kept intervals.

    This includes slivers dropped by ``keep_intervals``, the frame-grid / keyframe
    snapping, and any head or tail, so subtitles and chapters follow the cut video.
    """
    duration = max(info.duration, keep[-1][1])
    return TimeMap(complement(keep, 0.0, duration), duration)


def _partial(e: OSError, done: list[str]) -> str:
    """Message for a failure while moving outputs onto their final names."""
    if not done:
        return str(e)
    return (f"{e} (already updated: {', '.join(done)}; the other files of this episode "
            "still hold the previous export, if any)")


def _sidecar_error(path: Path, e: Exception) -> str:
    if isinstance(e, UnicodeDecodeError):
        return (f"{path.name}: subtitle file is not UTF-8 text ({e.reason} at byte {e.start}); "
                "re-save it as UTF-8 and export again")
    return f"{path.name}: cannot read subtitle file: {e}"


# ---------------------------------------------------------------- episode

def export_episode(tools: Tools, ep: EpisodeFiles, season_folder: Path, cuts: list[Interval],
                   out_dir: Path, mode: Mode = "smart",
                   progress: Callable[[float], None] | None = None) -> EpisodeResult:
    season_folder, out_dir = Path(season_folder), Path(out_dir)
    name = ep.video.name
    report = progress or (lambda _x: None)
    report(0.0)
    final = _out_path(ep.video, season_folder, out_dir)
    if not cuts:
        done: list[str] = []
        try:
            for src in [ep.video, *ep.sidecars]:   # the video first, as when trimming
                dst = _out_path(src, season_folder, out_dir)
                _copy_atomic(src, dst)
                done.append(dst.relative_to(out_dir).as_posix())
        except OSError as e:
            return EpisodeResult(name, "failed", None, _partial(e, done))
        report(1.0)
        return EpisodeResult(name, "copied")
    sidecars = [(side, _out_path(side, season_folder, out_dir)) for side in ep.sidecars]
    return _trim(tools, ep.video, sidecars, cuts, final, out_dir, mode, report, name)


def export_clip(tools: Tools, clip: Clip, season: Season, out_dir: Path, mode: Mode = "smart",
                progress: Callable[[float], None] | None = None) -> EpisodeResult:
    """Write one OP/ED as its own video: its episode with everything else cut away.
    Embedded subtitles come along, sidecar files do not."""
    out_dir, name = Path(out_dir), clip_file(season, clip)
    report = progress or (lambda _x: None)
    report(0.0)
    video = next((ep.video for ep in season.episodes if ep.video.name == clip.video), None)
    if video is None:
        return EpisodeResult(name, "failed", None, f"{clip.video} not found in the season folder", True)
    r = _trim(tools, video, [], [(0.0, clip.start), (clip.end, math.inf)], out_dir / name, out_dir,
              mode, report, name, title=clip.label)
    r.clip = True
    return r


def _trim(tools: Tools, video_file: Path, sidecars: list[tuple[Path, Path]], cuts: list[Interval],
          final: Path, out_dir: Path, mode: Mode, report: Callable[[float], None], name: str,
          title: str | None = None) -> EpisodeResult:
    """Write ``video_file`` without ``cuts`` to ``final``, and its ``(source, output)``
    sidecars. ``title`` replaces the file's own."""
    try:
        info = probe(tools, video_file)
        keep = _final_keep(tools, info, cuts, mode)
        if not keep:
            return EpisodeResult(name, "failed", mode, "the approved cuts leave nothing to keep"
                                 if title is None else "there are no pictures between its times")
        final.parent.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=".oped-work-", dir=final.parent))
    except FfmpegError as e:
        return EpisodeResult(name, "failed", mode, e.stderr.strip()[-500:] or str(e))
    except (OSError, ValueError, SmartCutError) as e:
        return EpisodeResult(name, "failed", mode, str(e))

    part = _part(final)
    try:
        tm = _time_map(info, keep)
        # Sidecars first: they are cheap and the most likely to be unreadable.
        sides: list[tuple[Path, Path]] = []
        for n, (side, dst) in enumerate(sidecars):
            tmp = work / "side" / str(n) / side.name
            try:
                retime_sidecar(side, tmp, tm)
            except (UnicodeDecodeError, pysubs2.exceptions.Pysubs2Error, av.error.FFmpegError,
                    ValueError) as e:
                return EpisodeResult(name, "failed", mode, _sidecar_error(side, e))
            sides.append((tmp, dst))
        report(0.02)

        # Most of the time goes here, and nearly all of it if the video is re-encoded
        share = 0.75 if mode == "smart" else 0.9
        video = cut_video(tools, info, keep, work / "v.mkv", mode, work,
                          lambda x: report(0.02 + share * x))

        def rest(x: float) -> None:
            report(0.02 + share + (0.98 - share) * x)

        rest(0.0)
        audio = (cut_audio(tools, info, keep, work / "a.mka", work, lambda x: rest(0.5 * x))
                 if info.audio() else None)
        rest(0.5)
        sub_ext = ".mp4" if info.container == "mp4" else ".mkv"
        subs = retime_embedded_subs(info, tm, work / f"subs{sub_ext}")
        meta = write_ffmetadata(info.chapters, tm, work / "chapters.ffmeta") if info.chapters else None
        rest(0.6)

        seconds = sum(b - a for a, b in keep)
        _mux(tools, info, video, audio, subs, meta, part, final.suffix.lower(), work, title,
             lambda s: rest(0.6 + 0.35 * min(1.0, s / seconds)))
        # The video first: it is the file most likely to be locked (open in a player).
        # If a later replace fails, the message names what was already updated.
        done: list[str] = []
        try:
            os.replace(part, final)
            done.append(final.relative_to(out_dir).as_posix())
            for tmp, dst in sides:
                dst.parent.mkdir(parents=True, exist_ok=True)
                os.replace(tmp, dst)
                done.append(dst.relative_to(out_dir).as_posix())
        except OSError as e:
            return EpisodeResult(name, "failed", mode, _partial(e, done))
        report(1.0)
        return EpisodeResult(name, "trimmed", mode)
    except SmartCutError as e:
        return EpisodeResult(name, "needs_fallback", mode, str(e))
    except FfmpegError as e:
        return EpisodeResult(name, "failed", mode, e.stderr.strip()[-500:] or str(e))
    except (OSError, ValueError, av.error.FFmpegError) as e:
        return EpisodeResult(name, "failed", mode, str(e))
    finally:
        _unlink(part)
        shutil.rmtree(work, ignore_errors=True)


def _mux(tools: Tools, info: MediaInfo, video: Path, audio: Path | None, subs: Path | None,
         meta: Path | None, part: Path, ext: str, work: Path, title: str | None = None,
         progress: Callable[[float], None] | None = None) -> None:
    fmt = _FORMATS.get(ext, "matroska")
    v = info.video()
    # Cover art: matroskadec exposes image attachments, and MP4 its covr atom, as
    # single-picture video streams with attached_pic, not as type ``t``. The matroska
    # muxer would write such a stream back as a png/mjpeg video *track*, so for MKV the
    # picture is extracted and re-attached; other containers map the stream as is.
    pics = [s for s in info.streams if s.kind == "video" and s.disposition.get("attached_pic") and s is not v]
    reattach = [(pic, _extract_picture(tools, info.path, pic, work / f"cover_{n}.bin"))
                for n, pic in enumerate(pics)] if fmt == "matroska" else []
    if reattach:
        pics = []
    cmd: list[str] = [tools.ffmpeg, "-v", "error", "-nostdin", "-y"]
    inputs = [video] + ([audio] if audio else []) + ([subs] if subs else []) + [info.path]
    for p in inputs:
        cmd += ["-i", str(p)]
    src = len(inputs) - 1
    meta_idx = -1
    if meta:
        cmd += ["-i", str(meta)]
        meta_idx = len(inputs)
    cmd += ["-map", "0:v"]
    k = 1
    if audio:
        cmd += ["-map", f"{k}:a"]
        k += 1
    if subs:
        cmd += ["-map", f"{k}:s"]
    elif info.subtitles():
        # Every cue was cut: keep the (now empty) streams, codec headers and all.
        cmd += ["-map", f"{src}:s", "-bsf:s", "noise=drop=1"]
    for pic in pics:
        cmd += ["-map", f"{src}:{pic.index}"]
    cmd += ["-map", f"{src}:t?", "-map_chapters", str(meta_idx), "-map_metadata", str(src), "-c", "copy"]
    if title is not None:
        cmd += ["-metadata", f"title={title}"]

    # Output stream order: first video, all audio, all subtitles (source order), cover
    # art, source attachments (they keep their own filename/mimetype tags), then the
    # re-attached MKV cover pictures, which ``-attach`` appends last.
    ordered = ([v] if v else []) + (info.audio() if audio else []) + info.subtitles() + pics
    for n, s in enumerate(ordered):
        cmd += _stream_args(n, s)
    n = len(ordered) + sum(1 for s in info.streams if s.kind == "attachment")
    for i, (pic, path) in enumerate(reattach):
        mime = pic.tags.get("mimetype") or _PIC_MIME.get(pic.codec, "image/jpeg")
        fname = pic.tags.get("filename") or f"cover_{i}{mimetypes.guess_extension(mime) or '.jpg'}"
        cmd += ["-attach", str(path), f"-metadata:s:{n + i}", f"mimetype={mime}",
                f"-metadata:s:{n + i}", f"filename={fname}"]

    if fmt == "matroska":
        cmd += ["-default_mode", "passthrough"]
    if fmt in _FASTSTART:
        cmd += ["-movflags", "+faststart"]
    cmd += ["-f", fmt, str(part)]
    run(cmd, progress=progress)


def _extract_picture(tools: Tools, src: Path, pic: StreamInfo, out: Path) -> Path:
    """Raw bytes of a single-picture (attached_pic) stream."""
    run([tools.ffmpeg, "-v", "error", "-nostdin", "-y", "-i", str(src), "-map", f"0:{pic.index}",
         "-c", "copy", "-frames:v", "1", "-f", "data", str(out)])
    return out


# ---------------------------------------------------------------- season

def export_season(tools: Tools, project: Project, season: Season, files: list[str],
                  modes: dict[str, Mode] | None = None,
                  progress: Callable[[str, float], None] | None = None,
                  clips: Sequence[Clip] = (),
                  results: list[EpisodeResult] | None = None) -> list[EpisodeResult]:
    """Export ``files``, then ``clips``, into the output folder. The overwrite check is the
    caller's job. ``progress`` gets a file's name (``clip_file`` for a clip) and 0 to 1, and
    may raise to stop. ``results`` is filled as the files finish, so the caller then still has
    those."""
    modes = modes or {}
    out_dir = output_folder(season.folder)
    out_dir.mkdir(parents=True, exist_ok=True)
    for d in season.font_dirs:
        shutil.copytree(d, _out_path(d, season.folder, out_dir), dirs_exist_ok=True)
    by_name = {ep.video.name: ep for ep in season.episodes}
    results = [] if results is None else results
    for f in files:
        ep = by_name.get(f)
        if ep is None:
            results.append(EpisodeResult(f, "failed", None, "episode not found in the season folder"))
            continue
        cb = (lambda x, f=f: progress(f, x)) if progress else None
        results.append(export_episode(tools, ep, season.folder, project.approved_intervals(f), out_dir,
                                      modes.get(f, "smart"), cb))
    for clip in clips:
        f = clip_file(season, clip)
        cb = (lambda x, f=f: progress(f, x)) if progress else None
        results.append(export_clip(tools, clip, season, out_dir, modes.get(f, "smart"), cb))
    return results


def work_estimate(project: Project, season: Season, files: list[str],
                  clips: Sequence[Clip] = ()) -> dict[str, float]:
    """How long each output takes compared with the others, in the order they are made.

    Trimming takes longest by far. A clip is as much work at its edges, but has little to
    copy. The shares are measured on 45 min episodes and only need to be about right."""
    sizes = {}
    for ep in season.episodes:
        try:
            sizes[ep.video.name] = float(ep.video.stat().st_size)
        except OSError:
            pass
    work = {f: sizes.get(f, 0.0) * (1.0 if project.approved_intervals(f) else 0.03) for f in files}
    work.update({clip_file(season, c): sizes.get(c.video, 0.0) * 0.4 for c in clips})
    return work
