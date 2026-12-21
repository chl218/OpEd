import os
from pathlib import Path

import pysubs2
import pytest

import oped.cutter as cutter
import oped.export as export
from fixtures import color_switch, extract_sub_events, frame_color, make_color_video, raise_, tone_switch, write_ass
from oped.cutter import SmartCutError
from oped.discovery import discover
from oped.export import (CLIPS_FOLDER, Clip, EpisodeResult, clip_file, existing_outputs, export_clip,
                         export_episode, export_season, op_ed_clips, output_folder, work_estimate)
from oped.media import FfmpegError, probe, run
from oped.project import Cut, EpisodeState, Project, Reference, load_project

FONT = Path(__file__).parent / "data" / "oped-test.ttf"
FRAME = 1 / 24


def build(tools, tmp_path):
    season_dir = tmp_path / "Show S1"
    src = make_color_video(tools, season_dir / "E1.mkv", [("red", 10), ("green", 10), ("blue", 10)],
                           audio_codecs=("aac", "flac"), ass_lines=[(1, 3, "a"), (25, 27, "b")],
                           image_sub=True, chapters=[(0, "A"), (12, "OP"), (20, "B")], font=FONT)
    write_ass(season_dir / "E1.en.ass", [(25, 27, "side")])
    make_color_video(tools, season_dir / "E2.mkv", [("red", 5)])
    (season_dir / "Fonts").mkdir(); (season_dir / "Fonts" / "x.ttf").write_bytes(b"0")
    return season_dir, discover(season_dir)


def test_export_episode_keeps_everything(tools, tmp_path):
    season_dir, season = build(tools, tmp_path)
    out_dir = output_folder(season_dir)
    r = export_episode(tools, season.episodes[0], season_dir, [(10, 20)], out_dir)
    assert r.status == "trimmed" and r.mode == "smart"
    info = probe(tools, out_dir / "E1.mkv")
    assert abs(info.duration - 20) < 0.1
    assert [s.kind for s in info.streams].count("audio") == 2
    assert [s.kind for s in info.streams].count("subtitle") == 2
    assert any(s.kind == "attachment" for s in info.streams)
    assert info.audio()[0].tags.get("language") == probe(tools, season_dir / "E1.mkv").audio()[0].tags.get("language")
    assert [c.title for c in info.chapters] == ["A", "B"]
    side = pysubs2.load(str(out_dir / "E1.en.ass"))
    assert side[0].start == 15000
    assert not list(out_dir.glob("*.part"))
    # Embedded cues in the FINAL file (text and image streams) follow the cut video.
    for stream in (0, 1):
        events = extract_sub_events(tools, out_dir / "E1.mkv", stream=stream)
        assert [(round(a, 2), round(b, 2)) for a, b in events] == [(1, 3), (15, 17)], (stream, events)


def test_cut_at_file_edges(tools, tmp_path):
    season_dir, season = build(tools, tmp_path)
    r = export_episode(tools, season.episodes[0], season_dir, [(0, 5), (25, 30)], output_folder(season_dir))
    assert r.status == "trimmed"
    assert abs(probe(tools, output_folder(season_dir) / "E1.mkv").duration - 20) < 0.1
    # Both embedded subtitle cues fell in the cuts; the (empty) streams are still kept.
    assert [s.kind for s in probe(tools, output_folder(season_dir) / "E1.mkv").streams].count("subtitle") == 2


def test_season_copies_uncut_and_fonts_and_reports_existing(tools, tmp_path):
    season_dir, season = build(tools, tmp_path)
    p = load_project(season)
    p.episodes["E1.mkv"].cuts.append(Cut("c", 10, 20, "approved"))
    p.episodes["E2.mkv"].cuts.append(Cut("d", 1, 2, "rejected"))
    res = export_season(tools, p, season, ["E1.mkv", "E2.mkv"])
    assert [r.status for r in res] == ["trimmed", "copied"]
    assert (output_folder(season_dir) / "Fonts" / "x.ttf").exists()
    assert output_folder(season_dir) / "E2.mkv" in existing_outputs(season, ["E2.mkv"])


def test_smart_failure_reports_needs_fallback(tools, tmp_path, monkeypatch):
    season_dir, season = build(tools, tmp_path)
    monkeypatch.setattr(export, "cut_video", raise_(SmartCutError("hevc main12")))
    r = export_episode(tools, season.episodes[0], season_dir, [(10, 20)], output_folder(season_dir))
    assert r.status == "needs_fallback" and "hevc" in r.message
    assert not (output_folder(season_dir) / "E1.mkv").exists()


# ---------------------------------------------------------------- beyond the plan


def _tagged_source(tools, tmp_path, name="E1.mkv"):
    """Source whose streams carry language/title tags and non-trivial default/forced flags."""
    plain = make_color_video(tools, tmp_path / "plain.mkv", [("red", 10), ("green", 10), ("blue", 10)],
                             audio_codecs=("aac", "flac"), ass_lines=[(1, 3, "a"), (25, 27, "b")],
                             image_sub=True, font=FONT)
    season_dir = tmp_path / "Tagged S1"
    season_dir.mkdir()
    src = season_dir / name
    run([tools.ffmpeg, "-v", "error", "-nostdin", "-y", "-i", str(plain), "-map", "0", "-c", "copy",
         "-metadata:s:v:0", "language=jpn",
         "-metadata:s:a:0", "language=jpn", "-metadata:s:a:0", "title=Japanese 2.0",
         "-metadata:s:a:1", "language=eng", "-metadata:s:a:1", "title=English FLAC",
         "-metadata:s:s:0", "language=eng", "-metadata:s:s:0", "title=Full Subs",
         "-metadata:s:s:1", "language=eng", "-metadata:s:s:1", "title=Signs",
         "-disposition:a:0", "default", "-disposition:a:1", "0",
         "-disposition:s:0", "0", "-disposition:s:1", "default+forced",
         str(src)])
    return season_dir, discover(season_dir)


def _meta(info):
    return [(s.kind, s.tags.get("language"), s.tags.get("title"),
             s.disposition.get("default"), s.disposition.get("forced"))
            for s in info.streams if s.kind != "attachment"]


def test_stream_tags_and_dispositions_survive(tools, tmp_path):
    season_dir, season = _tagged_source(tools, tmp_path)
    out_dir = output_folder(season_dir)
    r = export_episode(tools, season.episodes[0], season_dir, [(10, 20)], out_dir)
    assert r.status == "trimmed", r.message
    src, out = probe(tools, season_dir / "E1.mkv"), probe(tools, out_dir / "E1.mkv")
    assert _meta(src)[1:] == [("audio", "jpn", "Japanese 2.0", 1, 0), ("audio", "eng", "English FLAC", 0, 0),
                              ("subtitle", "eng", "Full Subs", 0, 0), ("subtitle", "eng", "Signs", 1, 1)]
    assert _meta(out) == _meta(src)
    att = [s for s in out.streams if s.kind == "attachment"]
    assert len(att) == 1 and att[0].tags.get("filename") == FONT.name


def test_off_grid_cuts_keep_sidecar_and_chapters_on_the_video(tools, tmp_path):
    """Cut times off the 24 fps grid plus a dropped 29 ms sliver: a plain TimeMap of the
    requested cuts would put the 20 s events ~70 ms late; they must follow the cut video."""
    season_dir = tmp_path / "Grid S1"
    make_color_video(tools, season_dir / "E1.mkv", [("red", 10), ("green", 10), ("blue", 10)],
                     chapters=[(0, "A"), (20, "B")])
    write_ass(season_dir / "E1.ass", [(20, 22, "blue")])
    season = discover(season_dir)
    out_dir = output_folder(season_dir)
    r = export_episode(tools, season.episodes[0], season_dir, [(5.0, 8.001), (8.03, 15.001)], out_dir)
    assert r.status == "trimmed", r.message
    out = out_dir / "E1.mkv"
    video_t = color_switch(tools, out, 9.5, 10.5, channel=2)        # source 20.0 s
    cue = pysubs2.load(str(out_dir / "E1.ass"))[0].start / 1000
    chapter = probe(tools, out).chapters[1]
    assert chapter.title == "B"
    assert abs(cue - video_t) < FRAME, (cue, video_t)
    assert abs(chapter.start - video_t) < FRAME, (chapter.start, video_t)


def test_keyframe_mode_keeps_audio_subs_and_chapters_with_the_video(tools, tmp_path):
    season_dir = tmp_path / "Key S1"
    make_color_video(tools, season_dir / "E1.mkv", [("red", 10), ("green", 10), ("blue", 10)],
                     chapters=[(0, "A"), (20, "B")])                  # keyframes every 2 s
    write_ass(season_dir / "E1.ass", [(20, 22, "blue")])
    season = discover(season_dir)
    out_dir = output_folder(season_dir)
    r = export_episode(tools, season.episodes[0], season_dir, [(5, 15.5)], out_dir, mode="keyframe")
    assert r.status == "trimmed" and r.mode == "keyframe", r.message
    out = out_dir / "E1.mkv"
    # Keyframe mode keeps 0..4 and 16..30, so source 20 s lands at 8 s (not 9.5 s).
    video_t = color_switch(tools, out, 7.5, 10.0, channel=2)
    audio_t = tone_switch(tools, out, 7.5, 10.0, 880, 1320)
    cue = pysubs2.load(str(out_dir / "E1.ass"))[0].start / 1000
    assert abs(video_t - 8.0) < 0.05
    assert abs(audio_t - video_t) < 0.03
    assert abs(cue - video_t) < FRAME and abs(probe(tools, out).chapters[1].start - video_t) < FRAME


def test_reexport_failure_never_leaves_part_or_clobbers_existing(tools, tmp_path, monkeypatch):
    season_dir, season = build(tools, tmp_path)
    out_dir = output_folder(season_dir)
    out_dir.mkdir()
    (out_dir / "E1.mkv").write_bytes(b"old video")
    (out_dir / "E1.en.ass").write_bytes(b"old subs")
    assert set(existing_outputs(season, ["E1.mkv", "E2.mkv"])) == {out_dir / "E1.mkv", out_dir / "E1.en.ass"}

    real_run = export.run

    def failing_mux(cmd, **kw):
        if any(str(c).endswith(".part") for c in cmd):
            Path(str(cmd[-1])).write_bytes(b"half")                # a half-written .part
            raise FfmpegError(cmd, "Error muxing: No space left on device")
        return real_run(cmd, **kw)

    monkeypatch.setattr(export, "run", failing_mux)
    r = export_episode(tools, season.episodes[0], season_dir, [(10, 20)], out_dir)
    assert r.status == "failed" and "No space left" in r.message
    assert (out_dir / "E1.mkv").read_bytes() == b"old video"
    assert (out_dir / "E1.en.ass").read_bytes() == b"old subs"
    assert sorted(p.name for p in out_dir.iterdir()) == ["E1.en.ass", "E1.mkv"]

    monkeypatch.setattr(export, "run", real_run)
    r = export_episode(tools, season.episodes[0], season_dir, [(10, 20)], out_dir)
    assert r.status == "trimmed"
    assert abs(probe(tools, out_dir / "E1.mkv").duration - 20) < 0.1
    assert pysubs2.load(str(out_dir / "E1.en.ass"))[0].start == 15000
    assert sorted(p.name for p in out_dir.iterdir()) == ["E1.en.ass", "E1.mkv"]


def test_undecodable_sidecar_fails_only_that_episode(tools, tmp_path):
    season_dir = tmp_path / "Enc S1"
    make_color_video(tools, season_dir / "E1.mkv", [("red", 4)])
    make_color_video(tools, season_dir / "E2.mkv", [("red", 4)])
    (season_dir / "E1.srt").write_bytes("1\n00:00:00,500 --> 00:00:01,000\n\xe9t\xe9\n".encode("cp1252"))
    season = discover(season_dir)
    p = load_project(season)
    for f in ("E1.mkv", "E2.mkv"):
        p.episodes[f].cuts.append(Cut(f, 1.5, 2.5, "approved"))
    res = export_season(tools, p, season, ["E1.mkv", "E2.mkv"])
    assert [r.status for r in res] == ["failed", "trimmed"]
    assert "E1.srt" in res[0].message and "UTF-8" in res[0].message
    out_dir = output_folder(season_dir)
    assert sorted(x.name for x in out_dir.iterdir()) == ["E2.mkv"]


def test_cuts_covering_everything_fail_clearly(tools, tmp_path):
    season_dir, season = build(tools, tmp_path)
    r = export_episode(tools, season.episodes[1], season_dir, [(0, 3), (2.98, 5)], output_folder(season_dir))
    assert r.status == "failed" and "nothing" in r.message.lower()
    assert not list(output_folder(season_dir).glob("*"))


def test_fansub_names_subs_folder_and_e1_vs_e10(tools, tmp_path):
    season_dir = tmp_path / "Sousou no Frieren [BD] 葬送のフリーレン"
    fansub = "[SubsPlease] Sousou no Frieren's - 01 (1080p) [A1B2C3D4]"
    make_color_video(tools, season_dir / f"{fansub}.mkv", [("red", 3), ("green", 3)])
    write_ass(season_dir / f"{fansub}.en.ass", [(4, 5, "x")])
    make_color_video(tools, season_dir / "E1.mkv", [("red", 3)])
    make_color_video(tools, season_dir / "E10.mkv", [("red", 3)])
    write_ass(season_dir / "E1.ass", [(2, 2.5, "one")])
    (season_dir / "Subs").mkdir()
    write_ass(season_dir / "Subs" / "E10.ass", [(2, 2.5, "ten")])
    season = discover(season_dir)
    p = load_project(season)
    p.episodes[f"{fansub}.mkv"].cuts.append(Cut("a", 1, 2, "approved"))
    p.episodes["E10.mkv"].cuts.append(Cut("b", 0, 1, "approved"))
    seen = []
    res = export_season(tools, p, season, [f"{fansub}.mkv", "E1.mkv", "E10.mkv"],
                        progress=lambda f, x: seen.append((f, x)))
    assert [r.status for r in res] == ["trimmed", "copied", "trimmed"], [r.message for r in res]
    out = output_folder(season_dir)
    assert out.name == season_dir.name + " (trimmed)"
    assert abs(probe(tools, out / f"{fansub}.mkv").duration - 5) < 0.1
    assert pysubs2.load(str(out / f"{fansub}.en.ass"))[0].start == 3000
    assert [e.text for e in pysubs2.load(str(out / "E1.ass"))] == ["one"]
    assert pysubs2.load(str(out / "E1.ass"))[0].start == 2000                # copied unchanged
    assert pysubs2.load(str(out / "Subs" / "E10.ass"))[0].start == 1000      # retimed, same rel path
    assert not (out / "E10.ass").exists()
    assert (f"{fansub}.mkv", 1.0) in seen and ("E10.mkv", 1.0) in seen


def test_mp4_stays_mp4_with_faststart(tools, tmp_path):
    season_dir = tmp_path / "Mp4 S1"
    make_color_video(tools, season_dir / "E1.mp4", [("red", 5), ("green", 5)],
                     ass_lines=[(1, 2, "a"), (7, 8, "b")], chapters=[(0, "A"), (6, "B")])
    season = discover(season_dir)
    out_dir = output_folder(season_dir)
    calls = []
    r = export_episode(tools, season.episodes[0], season_dir, [(2, 4)], out_dir, progress=calls.append)
    assert r.status == "trimmed", r.message
    info = probe(tools, out_dir / "E1.mp4")
    assert info.container == "mp4" and abs(info.duration - 8) < 0.1
    assert [s.codec for s in info.subtitles()] == ["mov_text"]
    assert [c.title for c in info.chapters] == ["A", "B"] and abs(info.chapters[1].start - 4) < 0.05
    data = (out_dir / "E1.mp4").read_bytes()
    assert data.find(b"moov") < data.find(b"mdat")                          # +faststart
    assert calls and calls[-1] == 1.0 and calls == sorted(calls)
    assert isinstance(r, EpisodeResult)


@pytest.mark.parametrize("ext", ["mkv", "mp4"])
def test_cover_art_is_kept(tools, tmp_path, ext):
    """matroskadec/mov expose cover art as an attached_pic video stream, not an attachment."""
    png = tmp_path / "cover.png"
    run([tools.ffmpeg, "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i", "color=c=yellow:s=64x64:d=1",
         "-frames:v", "1", str(png)])
    plain = make_color_video(tools, tmp_path / f"plain.{ext}", [("red", 3), ("green", 3)], font=FONT if ext == "mkv" else None)
    season_dir = tmp_path / "Cover S1"
    season_dir.mkdir()
    src = season_dir / f"E1.{ext}"
    if ext == "mkv":
        run([tools.ffmpeg, "-v", "error", "-nostdin", "-y", "-i", str(plain), "-map", "0", "-c", "copy",
             "-attach", str(png), "-metadata:s:t:1", "mimetype=image/png",
             "-metadata:s:t:1", "filename=cover.png", str(src)])
    else:
        run([tools.ffmpeg, "-v", "error", "-nostdin", "-y", "-i", str(plain), "-i", str(png),
             "-map", "0", "-map", "1", "-c", "copy", "-disposition:v:1", "attached_pic", str(src)])
    pics = lambda info: [(s.codec, s.tags.get("filename")) for s in info.streams
                         if s.kind == "video" and s.disposition.get("attached_pic")]
    assert len(pics(probe(tools, src))) == 1
    season = discover(season_dir)
    out_dir = output_folder(season_dir)
    r = export_episode(tools, season.episodes[0], season_dir, [(2, 4)], out_dir)
    assert r.status == "trimmed", r.message
    out = probe(tools, out_dir / f"E1.{ext}")
    assert pics(out) == pics(probe(tools, src))
    idx = next(s.index for s in out.streams if s.kind == "video" and s.disposition.get("attached_pic"))
    raw = run([tools.ffmpeg, "-v", "error", "-nostdin", "-i", str(out_dir / f"E1.{ext}"), "-map", f"0:{idx}",
               "-c", "copy", "-frames:v", "1", "-f", "data", "-"]).stdout
    assert raw == png.read_bytes()
    assert out.video().codec == "h264" and not out.video().disposition.get("attached_pic")
    assert abs(out.duration - 4) < 0.1
    if ext == "mkv":
        assert [s.tags.get("filename") for s in out.streams if s.kind == "attachment"] == [FONT.name]


def test_recap_episode_sidecar_is_retimed_with_its_own_cuts(tools, tmp_path):
    """`01.5.ass` must be written once, by episode 01.5, not overwritten by episode 01."""
    season_dir = tmp_path / "Recap S1"
    make_color_video(tools, season_dir / "[G] Show - 01.mkv", [("red", 6)])
    make_color_video(tools, season_dir / "[G] Show - 01.5.mkv", [("red", 6)])
    write_ass(season_dir / "[G] Show - 01.5.ass", [(4, 5, "recap")])
    season = discover(season_dir)
    p = load_project(season)
    p.episodes["[G] Show - 01.mkv"].cuts.append(Cut("a", 0, 1, "approved"))     # 01: cut 1 s
    p.episodes["[G] Show - 01.5.mkv"].cuts.append(Cut("b", 0, 3, "approved"))   # 01.5: cut 3 s
    names = [ep.video.name for ep in season.episodes]          # the GUI exports in season order
    assert names == ["[G] Show - 01.5.mkv", "[G] Show - 01.mkv"]
    res = export_season(tools, p, season, names)
    assert [r.status for r in res] == ["trimmed", "trimmed"], [r.message for r in res]
    ev = pysubs2.load(str(output_folder(season_dir) / "[G] Show - 01.5.ass"))[0]
    assert (ev.start, ev.end) == (1000, 2000)


def _old_outputs(season_dir):
    out_dir = output_folder(season_dir)
    out_dir.mkdir()
    (out_dir / "E1.mkv").write_bytes(b"old video")
    (out_dir / "E1.en.ass").write_bytes(b"old subs")
    return out_dir


def _replace_failing_on(monkeypatch, name):
    real = os.replace

    def replace(src, dst):
        if Path(dst).name == name:
            raise PermissionError(13, "The process cannot access the file (open in a player)", str(dst))
        return real(src, dst)

    monkeypatch.setattr(export.os, "replace", replace)


def test_video_is_replaced_before_sidecars(tools, tmp_path, monkeypatch):
    """S5: if the old output video is locked, the sidecars must not already be new."""
    season_dir, season = build(tools, tmp_path)
    out_dir = _old_outputs(season_dir)
    _replace_failing_on(monkeypatch, "E1.mkv")
    r = export_episode(tools, season.episodes[0], season_dir, [(10, 20)], out_dir)
    assert r.status == "failed" and "open in a player" in r.message
    assert "already updated" not in r.message
    assert (out_dir / "E1.mkv").read_bytes() == b"old video"
    assert (out_dir / "E1.en.ass").read_bytes() == b"old subs"
    assert sorted(p.name for p in out_dir.iterdir()) == ["E1.en.ass", "E1.mkv"]


def test_failed_sidecar_replace_names_the_updated_files(tools, tmp_path, monkeypatch):
    season_dir, season = build(tools, tmp_path)
    out_dir = _old_outputs(season_dir)
    _replace_failing_on(monkeypatch, "E1.en.ass")
    r = export_episode(tools, season.episodes[0], season_dir, [(10, 20)], out_dir)
    assert r.status == "failed"
    assert "already updated: E1.mkv" in r.message and "E1.en.ass" in r.message
    assert abs(probe(tools, out_dir / "E1.mkv").duration - 20) < 0.1
    assert (out_dir / "E1.en.ass").read_bytes() == b"old subs"
    assert sorted(p.name for p in out_dir.iterdir()) == ["E1.en.ass", "E1.mkv"]


def test_drive_root_has_no_sibling_output_folder():
    """S9: Path("E:/").with_name(...) raises a bare ValueError; say what is wrong instead."""
    root = Path(Path.cwd().anchor)
    with pytest.raises(export.OutputFolderError, match="drive root"):
        output_folder(root)
    assert issubclass(export.OutputFolderError, ValueError)

# ---------------------------------------------------------------- OP/ED as their own video

def test_op_ed_clips_are_the_approved_ones_once_each():
    refs = [Reference("o", "OP", "OP 1", "E1.mkv", 10, 20), Reference("e", "ED", "ED 1", "E9.mkv", 5, 9),
            Reference("x", "OP", "OP 2", "E1.mkv", 1, 2), Reference("o2", "OP", "OP 1", "E2.mkv", 40, 50)]
    p = Project(Path("S"), refs, {
        "E1.mkv": EpisodeState("E1.mkv", [Cut("a", 10, 20, "approved", "o"), Cut("b", 50, 60, "proposed", "x")]),
        "E2.mkv": EpisodeState("E2.mkv", [Cut("c", 11, 21, "approved", "o", 0.99), Cut("d", 60, 70, "approved", "e", 0.7),
                                          Cut("m", 80, 90, "approved"), Cut("n", 40, 50, "approved", "o2")]),
        "E3.mkv": EpisodeState("E3.mkv", [Cut("f", 61, 71, "approved", "e", 0.9)]),
        "E9.mkv": EpisodeState("E9.mkv", [Cut("g", 5, 9, "approved", "e")])})
    names = ["E1.mkv", "E2.mkv", "E3.mkv"]  # E9, with the ED's own cut, is not open
    assert op_ed_clips(p, names) == [Clip("OP 1", "E1.mkv", 10, 20), Clip("ED 1", "E3.mkv", 61, 71),
                                     Clip("OP 1 (2)", "E2.mkv", 40, 50)]
    assert op_ed_clips(p, [*names, "E9.mkv"])[1] == Clip("ED 1", "E9.mkv", 5, 9)


@pytest.mark.parametrize("mode", ["smart", "reencode"])
def test_export_clip_is_just_the_opening(tools, tmp_path, mode):
    season_dir, season = build(tools, tmp_path)
    out_dir, calls = output_folder(season_dir), []
    clip = Clip("OP: 1", "E1.mkv", 10, 20)
    assert clip_file(season, clip) == f"{CLIPS_FOLDER}/Show S1 - OP_ 1.mkv"
    r = export_clip(tools, clip, season, out_dir, mode, calls.append)
    assert r == EpisodeResult(clip_file(season, clip), "trimmed", mode, clip=True)
    out = out_dir / clip_file(season, clip)
    info = probe(tools, out)
    assert abs(info.duration - 10) < 0.1 and len(info.audio()) == 2
    for t in (0.0, 9.9):
        r_, g, b = frame_color(tools, out, t)
        assert g > 90 and r_ < 60 and b < 60
    title = run([tools.ffprobe, "-v", "error", "-show_entries", "format_tags=title", "-of",
                 "default=nw=1:nk=1", str(out)]).stdout.decode().strip()
    assert title == "OP: 1"  # not the episode's
    assert [p.name for p in out_dir.iterdir()] == [CLIPS_FOLDER]  # no episode, no sidecar, no leftovers
    assert [p.name for p in out.parent.iterdir()] == [out.name]
    assert calls[-1] == 1.0 and calls == sorted(calls)


def test_season_export_with_clips(tools, tmp_path):
    season_dir, season = build(tools, tmp_path)
    project = load_project(season)
    clip, gone = Clip("OP 1", "E1.mkv", 10, 20), Clip("ED 1", "nope.mkv", 1, 2)
    assert existing_outputs(season, [], [clip]) == []
    seen = []
    res = export_season(tools, project, season, [], clips=[clip, gone], progress=lambda f, x: seen.append((f, x)))
    assert [(r.file, r.status, r.clip) for r in res] == [
        (clip_file(season, clip), "trimmed", True), (clip_file(season, gone), "failed", True)]
    assert (clip_file(season, clip), 1.0) in seen
    assert existing_outputs(season, [], [clip]) == [output_folder(season_dir) / clip_file(season, clip)]


@pytest.mark.parametrize("mode", ["smart", "reencode"])
def test_progress_moves_while_the_video_is_cut_and_checked(tools, tmp_path, monkeypatch, mode):
    season_dir, season = build(tools, tmp_path)
    real_run, calls = cutter.run, []

    def run_reporting(cmd, progress=None, **k):  # the test video is too short to report often
        for s in (5, 10, 15) if progress else ():
            progress(s)
        return real_run(cmd, **k)

    monkeypatch.setattr(cutter, "run", run_reporting)
    r = export_episode(tools, season.episodes[0], season_dir, [(10, 20)], output_folder(season_dir),
                       mode, calls.append)
    assert r.status == "trimmed", r.message
    assert calls == sorted(calls) and calls[0] == 0 and calls[-1] == 1
    if mode == "smart":  # after each piece, and in the check
        assert len({c for c in calls if 0.02 < c < 0.02 + 0.75 * cutter.PIECES_SHARE}) >= 3, calls
        assert any(c == pytest.approx(0.77) for c in calls), calls
        return
    for x in (0.25, 0.5, 0.75):  # of the 20 s that are kept
        assert any(c == pytest.approx(0.02 + 0.9 * x, abs=0.001) for c in calls), (x, calls)


@pytest.mark.parametrize("mode", ["smart", "keyframe"])
@pytest.mark.parametrize("at", [0.03, 0.3, 0.8, 0.9])  # the first piece, later, the audio, the mux
def test_stopping_an_episode_leaves_nothing(tools, tmp_path, at, mode):
    season_dir, season = build(tools, tmp_path)

    class Stop(Exception):
        pass

    def progress(x):
        if x > at:
            raise Stop

    with pytest.raises(Stop):
        export_episode(tools, season.episodes[0], season_dir, [(10, 20)], output_folder(season_dir), mode, progress)
    assert list(output_folder(season_dir).iterdir()) == []


def test_work_estimate_knows_what_takes_long(tmp_path):
    season_dir = tmp_path / "S"
    season_dir.mkdir()
    for n in ("E1.mkv", "E2.mkv"):
        (season_dir / n).write_bytes(b"x" * 1000)
    season = discover(season_dir)
    project = load_project(season)
    project.episodes["E1.mkv"].cuts = [Cut("a", 1, 2, "approved")]
    clip = Clip("OP 1", "E1.mkv", 1, 2)
    est = work_estimate(project, season, ["E1.mkv", "E2.mkv", "gone.mkv"], [clip])
    assert list(est) == ["E1.mkv", "E2.mkv", "gone.mkv", clip_file(season, clip)]
    assert est["E1.mkv"] > 5 * est["E2.mkv"] > 0 and est["E1.mkv"] > 2 * est[clip_file(season, clip)] > 0


def test_results_so_far_are_there_when_a_season_export_is_stopped(tools, tmp_path):
    season_dir = tmp_path / "S"
    season_dir.mkdir()
    for n in ("E1.mkv", "E2.mkv"):
        (season_dir / n).write_bytes(b"x")
    season = discover(season_dir)

    def progress(name, x):
        if name == "E2.mkv":
            raise KeyboardInterrupt

    results = []
    with pytest.raises(KeyboardInterrupt):
        export_season(tools, load_project(season), season, ["E1.mkv", "E2.mkv"], progress=progress, results=results)
    assert [(r.file, r.status) for r in results] == [("E1.mkv", "copied")]
