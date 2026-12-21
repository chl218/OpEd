import shutil
import time

import pytest

from fixtures import dominant_freq, frame_color, make_color_video
from oped.media import ToolsMissing, find_tools, keyframes, probe, run


def test_find_tools_missing_gives_install_hint(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(ToolsMissing) as e:
        find_tools()
    assert "ffmpeg" in str(e.value) and ("winget" in str(e.value) or "brew" in str(e.value) or "apt" in str(e.value))


def test_probe_reports_streams_duration_chapters(tools, tmp_path):
    p = make_color_video(tools, tmp_path / "[Grp] Show - 01 (1080p) 'x' 日本.mkv",
                         [("red", 10), ("green", 10)], audio_codecs=("aac", "flac"),
                         ass_lines=[(1, 2, "hi")], chapters=[(0, "A"), (10, "B")])
    info = probe(tools, p)
    assert info.container == "mkv"
    assert abs(info.duration - 20) < 0.1
    assert [s.kind for s in info.streams][:4] == ["video", "audio", "audio", "subtitle"]
    assert info.subtitles()[0].is_text_sub
    assert [round(c.start) for c in info.chapters] == [0, 10]


def test_keyframes_follow_gop(tools, tmp_path):
    p = make_color_video(tools, tmp_path / "a.mkv", [("red", 10)], gop=48)
    kf = keyframes(tools, p)
    assert kf[0] == pytest.approx(0, abs=0.05)
    assert kf[1] == pytest.approx(2.0, abs=0.05)


def test_fixture_helpers(tools, tmp_path):
    p = make_color_video(tools, tmp_path / "a.mkv", [("red", 3), ("blue", 3)])
    assert frame_color(tools, p, 1.0)[0] > 200
    assert dominant_freq(tools, p, 4.0) == pytest.approx(880, rel=0.03)


def test_run_timeout_raises_ffmpeg_error():
    import sys

    import pytest

    from oped.media import FfmpegError, run

    with pytest.raises(FfmpegError, match="timed out"):
        run([sys.executable, "-c", "import time; time.sleep(5)"], capture=False, timeout=0.3)


@pytest.mark.parametrize("platform, hint", [("win32", "winget install Gyan.FFmpeg"),
                                             ("darwin", "brew install ffmpeg"),
                                             ("linux", "sudo apt install ffmpeg")])
def test_install_hint_per_os(monkeypatch, platform, hint):
    import oped.media as media

    monkeypatch.setattr(media.sys, "platform", platform)
    assert str(ToolsMissing(["ffmpeg"])).endswith(hint)


def test_run_reports_ffmpeg_progress_and_can_be_stopped(tools, tmp_path):
    from oped.media import FfmpegError, run

    cmd = [tools.ffmpeg, "-v", "error", "-f", "lavfi", "-i", "sine=d=2000", "-f", "null", "-"]
    seen = []
    assert run(cmd, progress=seen.append).returncode == 0
    assert seen == sorted(seen) and seen[-1] == pytest.approx(2000, abs=1)

    with pytest.raises(ZeroDivisionError):  # whatever progress raises stops ffmpeg
        run([*cmd[:3], "-re", *cmd[3:]], progress=lambda s: 1 / 0)

    with pytest.raises(FfmpegError, match="nope.mkv"):
        run([tools.ffmpeg, "-v", "error", "-i", str(tmp_path / "nope.mkv"), "-f", "null", "-"], progress=seen.append)


def test_run_can_be_stopped_before_there_is_any_output(tools):
    """An encoder can think for a while before its first frame."""
    with pytest.raises(ZeroDivisionError):
        run([tools.ffmpeg, "-v", "error", "-re", "-f", "lavfi", "-i", "testsrc=d=5", "-vf", "select=0",
             "-f", "null", "-"], progress=lambda s: 1 / 0)


class Stop(BaseException):
    pass


def test_run_can_be_stopped_by_a_check_and_still_gives_the_output(tools):
    cmd = [tools.ffmpeg, "-v", "error", "-f", "lavfi", "-i", "sine=d=60:r=12000", "-f", "s16le", "-"]
    calls = []
    out = run(cmd, check=lambda: calls.append(1)).stdout
    assert calls and len(out) == 60 * 12000 * 2

    def stop():
        raise Stop

    begun = time.monotonic()
    with pytest.raises(Stop):
        run([*cmd[:3], "-re", *cmd[3:]], check=stop)  # would take 60 s
    assert time.monotonic() - begun < 5
