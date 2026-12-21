import shutil
import subprocess
from pathlib import Path

import av
import pytest

import oped.cutter as cutter
from fixtures import color_switch as _color_switch, dominant_freq, frame_color, make_color_video
from fixtures import tone_switch as _tone_switch
from oped.cutter import SmartCutError, _stream_field, concat_list, cut_audio, cut_video, keyframe_intervals, snap_to_frames
from oped.media import probe, run

COLORS = [("red", 10), ("green", 10), ("blue", 10)]   # tones 440 / 880 / 1320


def _has_encoder(name: str) -> bool:
    ff = shutil.which("ffmpeg")
    if not ff:
        return False
    out = subprocess.run([ff, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    return any(line.split()[1:2] == [name] for line in out.splitlines() if line.strip())


@pytest.mark.parametrize("vcodec", [
    "libx264",
    pytest.param("libx265", marks=pytest.mark.skipif(
        not _has_encoder("libx265"), reason="ffmpeg lacks libx265")),
    pytest.param("libsvtav1", marks=pytest.mark.skipif(
        not _has_encoder("libsvtav1"), reason="ffmpeg lacks libsvtav1")),
])
def test_smart_cut_is_frame_exact_and_in_sync(tools, tmp_path, vcodec):
    src = make_color_video(tools, tmp_path / "it's [x] 01.mkv", COLORS, vcodec=vcodec, audio_codecs=("aac", "flac"))
    info = probe(tools, src)
    keep = [(0, 5.0), (15.0, 30)]                     # cut 5..15, mid-GOP on both sides
    v = cut_video(tools, info, keep, tmp_path / "v.mkv", "smart", tmp_path)
    a = cut_audio(tools, info, keep, tmp_path / "a.mka", tmp_path)
    assert abs(probe(tools, v).duration - 20) < 0.1
    assert frame_color(tools, v, 4.96)[0] > 200        # last red frame
    assert frame_color(tools, v, 5.01)[1] > 100        # first green frame
    assert frame_color(tools, v, 10.05)[2] > 200       # blue
    assert dominant_freq(tools, a, 4.7) == pytest.approx(440, rel=0.03)
    assert dominant_freq(tools, a, 5.3) == pytest.approx(880, rel=0.03)
    assert dominant_freq(tools, a, 5.3, stream=1) == pytest.approx(880, rel=0.03)


def test_short_interval_inside_one_gop(tools, tmp_path):
    src = make_color_video(tools, tmp_path / "s.mkv", COLORS)
    v = cut_video(tools, probe(tools, src), [(10.3, 11.1)], tmp_path / "v.mkv", "smart", tmp_path)
    assert abs(probe(tools, v).duration - 0.8) < 0.1


def test_unsupported_codec_raises_smartcuterror(tools, tmp_path):
    src = make_color_video(tools, tmp_path / "m.mkv", COLORS, vcodec="mpeg4")
    with pytest.raises(SmartCutError):
        cut_video(tools, probe(tools, src), [(0, 5)], tmp_path / "v.mkv", "smart", tmp_path)


@pytest.mark.parametrize("mode", ["reencode", "keyframe"])
def test_fallback_modes(tools, tmp_path, mode):
    src = make_color_video(tools, tmp_path / "f.mkv", COLORS, vcodec="mpeg4")
    v = cut_video(tools, probe(tools, src), [(0, 5), (15, 30)], tmp_path / "v.mkv", mode, tmp_path)
    tol = 0.1 if mode == "reencode" else 2.5
    assert abs(probe(tools, v).duration - 20) < tol


def test_concat_list_escapes_quotes():
    assert "file 'it'\\''s.mkv'" in concat_list([(Path("it's.mkv"), 1.0, 2.0)])


def test_no_stray_temp_files(tools, tmp_path, monkeypatch):
    src_dir = tmp_path / "src"
    out_dir = tmp_path / "out 日本 [1]"
    work = tmp_path / "work"
    for d in (src_dir, out_dir, work):
        d.mkdir()
    src = make_color_video(tools, src_dir / "ep 'q' [1] 第1話.mkv", COLORS)
    info = probe(tools, src)
    cut_video(tools, info, [(0, 5.0), (15.0, 30)], out_dir / "v.mkv", "smart", work)
    cut_audio(tools, info, [(0, 5.0), (15.0, 30)], out_dir / "a.mka", work)
    assert sorted(p.name for p in out_dir.iterdir()) == ["a.mka", "v.mkv"]
    assert list(work.iterdir()) == []

    def broken_validate(*args, **kwargs):
        raise SmartCutError("injected")

    monkeypatch.setattr(cutter, "_validate", broken_validate)
    with pytest.raises(SmartCutError):
        cut_video(tools, info, [(0, 5.0)], out_dir / "bad.mkv", "smart", work)
    assert sorted(p.name for p in out_dir.iterdir()) == ["a.mka", "v.mkv"]
    assert list(work.iterdir()) == []


def test_snap_to_frames_uses_the_video_frame_grid(tools, tmp_path):
    src = make_color_video(tools, tmp_path / "g.mkv", COLORS)          # 24 fps, ms timestamps
    snapped = snap_to_frames(tools, probe(tools, src), [(0, 5.01), (15.03, 30), (29.99, 29.995)])
    assert snapped == [pytest.approx((0, 5.042), abs=0.001), pytest.approx((15.042, 30.0), abs=0.001)]


def test_off_grid_cuts_keep_audio_in_sync_with_video(tools, tmp_path):
    src = make_color_video(tools, tmp_path / "o.mkv", COLORS, audio_codecs=("aac", "flac"))
    info = probe(tools, src)
    keep = [(0, 5.01), (15.03, 30)]                    # neither boundary is on the 24 fps grid
    v = cut_video(tools, info, keep, tmp_path / "v.mkv", "smart", tmp_path)
    a = cut_audio(tools, info, keep, tmp_path / "a.mka", tmp_path)
    # Source green->blue at 20.0 s; it must land at the same output time in video and audio.
    video_t = _color_switch(tools, v, 9.5, 10.5, channel=2)
    for stream in (0, 1):
        audio_t = _tone_switch(tools, a, 9.5, 10.5, 880, 1320, stream)
        assert abs(audio_t - video_t) < 0.008, (stream, audio_t, video_t)


@pytest.mark.parametrize("vcodec", [
    "libx264",
    pytest.param("libx265", marks=pytest.mark.skipif(
        not _has_encoder("libx265"), reason="ffmpeg lacks libx265")),
    pytest.param("libsvtav1", marks=pytest.mark.skipif(
        not _has_encoder("libsvtav1"), reason="ffmpeg lacks libsvtav1")),
])
@pytest.mark.parametrize("ext", ["mkv", "mp4"])
def test_smart_cut_source_without_bframes(tools, tmp_path, vcodec, ext):
    src = make_color_video(tools, tmp_path / f"nb.{ext}", COLORS, fps="24000/1001", vcodec=vcodec,
                           vopts=("-bf", "0"))
    v = cut_video(tools, probe(tools, src), [(0, 5), (15, 30)], tmp_path / "v.mkv", "smart", tmp_path)
    assert abs(probe(tools, v).duration - 20) < 0.1
    assert frame_color(tools, v, 4.9)[0] > 200
    assert frame_color(tools, v, 5.06)[1] > 100


def test_keyframe_intervals_are_what_keyframe_mode_keeps(tools, tmp_path):
    src = make_color_video(tools, tmp_path / "k.mkv", COLORS)           # keyframes every 2 s
    info = probe(tools, src)
    keep = [(0, 5), (15.5, 30)]
    kf = keyframe_intervals(tools, info, keep)
    assert kf == [pytest.approx((0, 4), abs=0.001), pytest.approx((16, info.duration), abs=0.001)]
    v = cut_video(tools, info, keep, tmp_path / "v.mkv", "keyframe", tmp_path)
    a = cut_audio(tools, info, kf, tmp_path / "a.mka", tmp_path)
    assert abs(probe(tools, v).duration - sum(e - s for s, e in kf)) < 0.1
    # Source green->blue at 20 s lands at 4 + 4 = 8 s in both video and audio.
    video_t = _color_switch(tools, v, 7.5, 8.5, channel=2)
    audio_t = _tone_switch(tools, a, 7.5, 8.5, 880, 1320)
    assert abs(video_t - 8.0) < 0.05 and abs(audio_t - video_t) < 0.03


def test_keyframe_intervals_merge_overlapping_snaps(tools, tmp_path):
    src = make_color_video(tools, tmp_path / "k2.mkv", COLORS)
    info = probe(tools, src)
    # (6.1, 6.3) snaps to 6..8 and (6.5, 30) starts at 6 again: 6..8 must not be kept twice.
    kf = keyframe_intervals(tools, info, [(0, 5.5), (6.1, 6.3), (6.5, 30)])
    assert kf == [pytest.approx((0, info.duration), abs=0.001)]


@pytest.mark.skipif(not _has_encoder("libsvtav1"), reason="ffmpeg lacks libsvtav1")
@pytest.mark.parametrize("mode", ["smart", "reencode"])
def test_ten_bit_av1_stays_ten_bit_av1(tools, tmp_path, mode):
    eight = make_color_video(tools, tmp_path / "8.mkv", COLORS)
    src = tmp_path / "10.mkv"
    run([tools.ffmpeg, "-v", "error", "-nostdin", "-y", "-i", str(eight), "-c:v", "libsvtav1",
         "-preset", "10", "-g", "48", "-pix_fmt", "yuv420p10le", "-c:a", "copy", str(src)])
    v = cut_video(tools, probe(tools, src), [(0, 5), (15, 30)], tmp_path / "v.mkv", mode, tmp_path)
    assert abs(probe(tools, v).duration - 20) < 0.1
    assert _stream_field(tools, v, "codec_name") == "av1"
    assert _stream_field(tools, v, "pix_fmt") == "yuv420p10le"
    assert frame_color(tools, v, 4.9)[0] > 200 and frame_color(tools, v, 5.06)[1] > 100


# ---------------------------------------------------------------- checking a smart cut

def test_check_windows_cover_encoded_pieces_and_every_edge():
    def piece(kind, seconds):
        return cutter._Piece(kind, 1000.0, 1000.0 + seconds)  # source times do not matter

    pieces = [piece("copy", 100), piece("encode", 30), piece("copy", 300), piece("copy", 50)]
    assert cutter._check_windows(pieces) == [(0, 10), (90, 140), (420, 440), (470, 480)]
    assert cutter._check_windows([piece("encode", 3), piece("copy", 12)]) == [(0, 15)]


def _spoiled(tools, tmp_path, bsf):
    """A 30 s, 24 fps video of 720 frames with ``bsf`` applied to its packets."""
    src = make_color_video(tools, tmp_path / "src.mkv", COLORS)
    out = tmp_path / "spoiled.mkv"
    run([tools.ffmpeg, "-v", "error", "-nostdin", "-y", "-i", str(src), "-map", "0:v:0",
         "-c", "copy", "-bsf:v", bsf, str(out)])
    return out


def test_check_finds_damage_in_its_windows(tools, tmp_path):
    bad = _spoiled(tools, tmp_path, "noise=amount=if(between(n\\,480\\,500)\\,2\\,0)")  # 20 s to 21 s
    with pytest.raises(SmartCutError, match="decode check"):
        cutter._validate(tools, bad, 30.0, 720, [(15.0, 25.0)])
    cutter._validate(tools, bad, 30.0, 720, [(0.0, 10.0)])  # the accepted limit


def test_check_finds_missing_frames_outside_its_windows(tools, tmp_path):
    short = _spoiled(tools, tmp_path, "noise=drop=between(n\\,480\\,500)")
    assert abs(probe(tools, short).duration - 30) < 0.1  # the length alone does not give it away
    with pytest.raises(SmartCutError, match="699 frames, expected 720"):
        cutter._validate(tools, short, 30.0, 720, [(0.0, 10.0)])


@pytest.mark.parametrize("seen", [(240, "reference missing"), (0, "")])
def test_a_suspicious_window_is_settled_by_the_whole_video(tools, tmp_path, monkeypatch, seen):
    src = make_color_video(tools, tmp_path / "w.mkv", COLORS)
    calls = []

    def decode(tools, path, window=None, progress=None):
        calls.append(window)
        return seen if window else (720, "")

    monkeypatch.setattr(cutter, "_decode", decode)
    cutter._validate(tools, src, 30.0, 720, [(0.0, 10.0), (20.0, 30.0)])
    assert calls == [(0.0, 10.0), None]


def test_smart_cut_decodes_only_around_the_cuts(tools, tmp_path, monkeypatch):
    src = make_color_video(tools, tmp_path / "p.mkv", COLORS)
    monkeypatch.setattr(cutter, "CHECK_AROUND", 1.0)
    windows, decode = [], cutter._decode

    def spy(tools, path, window=None, progress=None):
        windows.append(window)
        return decode(tools, path, window, progress)

    monkeypatch.setattr(cutter, "_decode", spy)
    done = []
    cut_video(tools, probe(tools, src), [(0, 5.0), (15.0, 30)], tmp_path / "v.mkv", "smart", tmp_path,
              done.append)
    assert None not in windows and sum(b - a for a, b in windows) < 10
    assert done == sorted(done) and done[-1] == pytest.approx(1.0)


def _audio_ahead(src, out, ahead):
    """Remux ``src`` with every audio packet stored ``ahead`` seconds before the video of its
    time, as some releases have it. The timestamps stay the same."""
    with av.open(str(src)) as i, av.open(str(out), "w", options={
            "max_interleave_delta": "1", "avoid_negative_ts": "disabled"}) as o:
        streams = {s.index: o.add_stream_from_template(s) for s in i.streams}
        packets = [p for p in i.demux() if p.size]
        unset = [p for p in packets if p.dts is None]  # the first ones, if there are B-frames
        for n, p in enumerate(unset):
            p.dts = n - len(unset)
        packets.sort(key=lambda p: float(p.dts * p.time_base) - (ahead if p.stream.type == "audio" else 0))
        for p in packets:
            p.stream = streams[p.stream.index]
            o.mux(p)


@pytest.mark.parametrize("vopts", [("-bf", "0"), ("-bf", "2")])
def test_copied_part_keeps_its_last_frames_when_the_audio_is_stored_ahead(tools, tmp_path, vopts):
    plain = make_color_video(tools, tmp_path / "plain.mkv", COLORS, vopts=vopts)
    src = tmp_path / "ahead.mkv"
    _audio_ahead(plain, src, 0.5)
    keep = [(0, 5.0), (15.0, 25.0)]
    v = cut_video(tools, probe(tools, src), keep, tmp_path / "v.mkv", "smart", tmp_path)
    assert cutter._decode(tools, v)[0] == 15 * 24
    pts = sorted(p.pts for p in cutter._video_packets(tools, v))
    assert max(b - a for a, b in zip(pts, pts[1:])) < 0.05  # no gap at a join


@pytest.mark.parametrize("vopts", [("-bf", "0"), ("-bf", "2")])
def test_keyframe_mode_keeps_the_last_frames_when_the_audio_is_stored_ahead(tools, tmp_path, vopts):
    plain = make_color_video(tools, tmp_path / "plain.mkv", COLORS, vopts=vopts)  # keyframes every 2 s
    src = tmp_path / "ahead.mkv"
    _audio_ahead(plain, src, 0.5)
    info = probe(tools, src)
    keep = [(0, 4.2), (15.8, 24.2), (27.8, 30)]  # the last one runs to the end of the file
    v = cut_video(tools, info, keep, tmp_path / "v.mkv", "keyframe", tmp_path)
    assert cutter._decode(tools, v) == ((4 + 8 + 2) * 24, "")
    pts = sorted(p.pts for p in cutter._video_packets(tools, v))
    assert max(b - a for a, b in zip(pts, pts[1:])) < 0.05  # no gap at a join
