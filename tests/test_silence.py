import wave

import numpy as np
import pytest

from oped.media import probe, run
from oped.silence import HOP, fill_silence, quiet_reach

LOUD = -20.0


def _db(*parts):
    """Levels going outward from a cut's edge: (seconds, from dB, to dB) pieces."""
    return np.concatenate([np.zeros(0), *(np.linspace(a, b, round(s / HOP)) for s, a, b in parts)])


def _reach(*parts):
    silence, fade = quiet_reach(_db(*parts))
    return silence * HOP, fade * HOP


def test_nothing_quiet_nearby():
    assert _reach((10, LOUD, LOUD)) == (0, 0)
    assert _reach((3, LOUD, LOUD), (2, -90, -90), (5, LOUD, LOUD)) == (0, 0)  # too far away
    assert _reach((0.05, -90, -90), (5, LOUD, LOUD)) == (0, 0)  # a gap between two notes
    assert _reach((5, -45, -45), (5, LOUD, LOUD)) == (0, 0)  # a quiet scene is not silence
    assert _reach() == (0, 0)


def test_silence_is_filled_to_its_far_end():
    assert _reach((2, -90, -90), (5, LOUD, LOUD)) == pytest.approx((2, 2), abs=0.06)
    # the last notes ring on for a moment before it goes silent
    assert _reach((0.75, -24, -28), (0.5, -90, -90), (5, LOUD, LOUD)) == pytest.approx((1.25, 1.25), abs=0.06)
    # to the end of what there is
    assert _reach((3, -90, -90)) == pytest.approx((3, 3), abs=0.06)


def test_the_longest_silence_nearby_wins():
    got = _reach((0.2, -90, -90), (0.5, LOUD, LOUD), (2, -90, -90), (5, LOUD, LOUD))
    assert got == pytest.approx((2.7, 2.7), abs=0.06)


def test_a_fade_is_followed_to_where_it_begins():
    # like the end credits in the sample season: 42:19.25 back to 42:14.4
    silence, fade = _reach((0.7, -101, -75), (1.0, -75, -62), (1.4, -62, -46), (2.6, -46, -35), (1, -35, -38),
                           (1, -38, -46), (4, -40, -30))
    assert 2.5 < silence < 3.0 and fade == pytest.approx(5.0, abs=0.3)


def test_a_fade_does_not_run_on_into_a_steady_scene():
    silence, fade = _reach((1, -90, -90), (2, -50, -30), (8, -30, -30))
    assert silence == pytest.approx(1, abs=0.15) and fade == pytest.approx(2.7, abs=0.3)


# ---------------------------------------------------------------- real media

def _media(tools, path, pictures, sound):
    """``pictures``: (color, seconds); ``sound``: (seconds, from dB, to dB) of a tone."""
    db = np.concatenate([np.linspace(a, b, round(s * 12000)) for s, a, b in sound])
    pcm = np.sin(np.arange(len(db)) * 2 * np.pi * 440 / 12000) * 10 ** (db / 20) * 2 ** 0.5
    wav = path.with_suffix(".wav")
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(12000)
        w.writeframes((pcm * 32767).astype("<i2").tobytes())
    n = len(pictures)
    inputs = [x for c, d in pictures for x in ("-f", "lavfi", "-i", f"color=c={c}:s=160x90:r=24:d={d}")]
    run([tools.ffmpeg, "-v", "error", "-y", *inputs, "-i", str(wav), "-filter_complex",
         "".join(f"[{i}:v]" for i in range(n)) + f"concat=n={n}:v=1:a=0[v]", "-map", "[v]", "-map", f"{n}:a",
         "-c:v", "libx264", "-c:a", "flac", str(path)])
    return probe(tools, path)


# a scene to 20 s, whose sound fades out until 28; silence to 30; music to 50; silence to 52
SOUND = [(20, -20, -20), (8, -20, -88), (2, -96, -96), (20, -20, -20), (2, -96, -96), (8, -20, -20)]


@pytest.mark.parametrize("black_from,start", [
    (15, 20.4),  # black all through the fade: to where it begins
    (22, 22.0),  # the scene is still on during the start of the fade: that stays
])
def test_fill_silence_follows_a_fade_only_over_black(tools, tmp_path, black_from, start):
    info = _media(tools, tmp_path / "[A] 01 'x' 日本.mkv", [("green", black_from), ("black", 60 - black_from)], SOUND)
    got = fill_silence(tools, info, 30.0, 49.5)
    assert got == pytest.approx((start, 52.0), abs=0.35)


def test_fill_silence_over_a_picture_takes_only_the_silence(tools, tmp_path):
    info = _media(tools, tmp_path / "a.mkv", [("green", 60)], SOUND)
    start, end = fill_silence(tools, info, 30.0, 49.5)
    assert 23.0 < start < 24.0 and end == pytest.approx(52, abs=0.1)  # below -50 dB from 23.5 s
    assert fill_silence(tools, info, 10.0, 15.0) == (10.0, 15.0)


@pytest.mark.parametrize("start,end", [(28.6, 50.4), (30.6, 49.0), (20.6, 51.9)])
def test_fill_silence_from_an_end_that_is_a_little_off(tools, tmp_path, start, end):
    """In the silence, just inside the music, or already where it belongs."""
    info = _media(tools, tmp_path / "a.mkv", [("black", 60)], SOUND)
    assert fill_silence(tools, info, start, end) == pytest.approx((20.4, 52.0), abs=0.35)


def test_fill_silence_never_makes_a_cut_shorter(tools, tmp_path):
    info = _media(tools, tmp_path / "a.mkv", [("green", 30)], [(10, -20, -20), (0.5, -96, -96), (9, -20, -20), (0.5, -96, -96), (10, -20, -20)])
    assert fill_silence(tools, info, 9.7, 20.3) == (9.7, 20.3)


def test_fill_silence_at_the_edges_of_the_file(tools, tmp_path):
    info = _media(tools, tmp_path / "a.mkv", [("green", 12)], [(2, -96, -96), (8, -20, -20), (2, -96, -96)])
    assert fill_silence(tools, info, 2.0, 10.0) == (0.0, info.duration)
    assert fill_silence(tools, info, 0.0, info.duration) == (0.0, info.duration)


def test_no_audio_leaves_the_cut_alone(tools, tmp_path):
    path = tmp_path / "mute.mkv"
    run([tools.ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=160x90:d=5", str(path)])
    assert fill_silence(tools, probe(tools, path), 1.0, 2.0) == (1.0, 2.0)
