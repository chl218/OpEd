import wave

import numpy as np
import pytest

from oped.media import probe, run
from oped.gaps import HOP, fill_gap, quiet_reach

LOUD = -20.0


def _db(*parts):
    """Levels going outward from a cut's edge: (seconds, from dB, to dB) pieces."""
    return np.concatenate([np.zeros(0), *(np.linspace(a, b, round(s / HOP)) for s, a, b in parts)])


def _reach(*parts):
    return quiet_reach(_db(*parts)) * HOP


def test_nothing_quiet_nearby():
    assert _reach((10, LOUD, LOUD)) == 0
    assert _reach((3, LOUD, LOUD), (2, -90, -90), (5, LOUD, LOUD)) == 0  # too far away
    assert _reach((0.05, -90, -90), (5, LOUD, LOUD)) == 0  # a gap between two notes
    assert _reach((5, -45, -45), (5, LOUD, LOUD)) == 0  # a quiet scene is not silence
    assert _reach() == 0


def test_silence_is_filled_to_its_far_end():
    assert _reach((2, -90, -90), (5, LOUD, LOUD)) == pytest.approx(2, abs=0.06)
    # the last notes ring on for a moment before it goes silent
    assert _reach((0.75, -24, -28), (0.5, -90, -90), (5, LOUD, LOUD)) == pytest.approx(1.25, abs=0.06)
    assert _reach((3, -90, -90)) == pytest.approx(3, abs=0.06)  # to the end of what there is


def test_the_longest_silence_nearby_wins():
    got = _reach((0.2, -90, -90), (0.5, LOUD, LOUD), (2, -90, -90), (5, LOUD, LOUD))
    assert got == pytest.approx(2.7, abs=0.06)


# ---------------------------------------------------------------- real media

TEXT = "black,drawbox=x=40:y=40:w=20:h=6:color=white:t=fill"  # 0.8 % of the picture, like credits
STARS = "black,drawbox=x=30:y=20:w=8:h=6:color=gray:t=fill"


def _media(tools, path, pictures, sound):
    """``pictures``: (color, seconds); ``sound``: (seconds, from dB, to dB) of a tone."""
    db = np.concatenate([np.linspace(a, b, round(s * 12000)) for s, a, b in sound])
    pcm = np.sin(np.arange(len(db)) * 2 * np.pi * 440 / 12000) * 10 ** (db / 20) * 2 ** 0.5
    wav = path.with_suffix(".wav")
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(12000)
        w.writeframes((pcm * 32767).astype("<i2").tobytes())
    n, inputs, chains = len(pictures), [], []
    for i, (look, d) in enumerate(pictures):
        color, _, box = look.partition(",")
        inputs += ["-f", "lavfi", "-i", f"color=c={color}:s=160x90:r=24:d={d}"]
        chains.append(f"[{i}:v]{box or 'null'}[p{i}]")
    run([tools.ffmpeg, "-v", "error", "-y", *inputs, "-i", str(wav), "-filter_complex",
         ";".join(chains) + ";" + "".join(f"[p{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[v]",
         "-map", "[v]", "-map", f"{n}:a", "-c:v", "libx264", "-c:a", "flac", str(path)])
    return probe(tools, path)


LOUD_60 = [(60, -20, -20)]
# loud to 20 s, fading out until 28; silence to 30; music to 50; silence to 52
SOUND = [(20, -20, -20), (8, -20, -88), (2, -96, -96), (20, -20, -20), (2, -96, -96), (8, -20, -20)]


@pytest.mark.parametrize("kind", ["OP", "ED"])
@pytest.mark.parametrize("sound", [LOUD_60, SOUND])
def test_both_ends_go_to_the_edge_of_the_black(tools, tmp_path, kind, sound):
    """Whatever the sound does: it may still be fading out, or be silent for longer."""
    info = _media(tools, tmp_path / "[A] 01 'x' 日本.mkv",
                  [("green", 25), ("black", 5), ("red", 20), ("black", 1), ("blue", 9)], sound)
    assert fill_gap(tools, info, 30.0, 49.5, kind) == pytest.approx((25, 51), abs=0.05)
    assert fill_gap(tools, info, 29.0, 50.5, kind) == pytest.approx((25, 51), abs=0.05)  # inside it
    assert fill_gap(tools, info, 30.6, 49.0, kind) == pytest.approx((25, 51), abs=0.05)  # a bit off
    assert fill_gap(tools, info, 25.0, 51.0, kind) == pytest.approx((25, 51), abs=0.05)  # there already


def test_the_first_and_last_dots_of_a_fade_are_not_black(tools, tmp_path):
    """A scene that fades in or out from black shows as a few bright dots for some frames."""
    dots = "black,drawbox=x=80:y=40:w=4:h=2:color=white:t=fill"  # 0.06 % of the picture
    pictures = [("green", 19.75), (dots, 0.25), ("black", 1), ("red", 20), ("black", 1), (dots, 0.25), ("blue", 17.75)]
    info = _media(tools, tmp_path / "a.mkv", pictures, LOUD_60)
    assert fill_gap(tools, info, 21.0, 41.0, "OP") == pytest.approx((20, 42), abs=0.03)
    assert fill_gap(tools, info, 21.0, 41.0, "ED") == pytest.approx((20, 42), abs=0.03)


def test_black_that_is_never_quite_clean_still_counts(tools, tmp_path):
    dots = "black,drawbox=x=80:y=40:w=4:h=2:color=white:t=fill"
    info = _media(tools, tmp_path / "a.mkv", [("green", 20), (dots, 1), ("red", 20), (dots, 1), ("blue", 18)], LOUD_60)
    assert fill_gap(tools, info, 21.0, 41.0, "OP") == pytest.approx((20, 42), abs=0.03)


def test_an_ending_begins_before_the_first_credits_on_black(tools, tmp_path):
    pictures = [("green", 20), ("black", 2), (TEXT, 3), ("black", 1), (TEXT, 24), ("green", 10)]
    info = _media(tools, tmp_path / "a.mkv", pictures, LOUD_60)
    assert fill_gap(tools, info, 30.0, 49.5, "ED")[0] == pytest.approx(20, abs=0.05)
    # an opening does not run through a dark scene with a title before it
    assert fill_gap(tools, info, 26.0, 40.0, "OP")[0] == pytest.approx(25, abs=0.05)


def test_an_opening_does_not_run_into_stars_or_a_title_after_it(tools, tmp_path):
    pictures = [("green", 20), ("red", 20), ("black", 2), (STARS, 3), (TEXT, 3), (STARS, 2), ("green", 10)]
    info = _media(tools, tmp_path / "a.mkv", pictures, LOUD_60)
    assert fill_gap(tools, info, 20.0, 40.0, "OP") == pytest.approx((20, 42), abs=0.05)


def test_without_black_the_silence_is_filled(tools, tmp_path):
    info = _media(tools, tmp_path / "a.mkv", [("green", 60)], SOUND)
    start, end = fill_gap(tools, info, 30.0, 49.5, "ED")
    assert 23.0 < start < 24.0 and end == pytest.approx(52, abs=0.1)  # below -50 dB from 23.5 s
    assert fill_gap(tools, info, 10.0, 15.0, "OP") == (10.0, 15.0)


def test_a_silence_that_leads_to_black(tools, tmp_path):
    info = _media(tools, tmp_path / "a.mkv", [("green", 21), ("black", 3), ("red", 36)], SOUND)
    assert fill_gap(tools, info, 30.0, 45.0, "OP")[0] == pytest.approx(21, abs=0.05)


def test_never_makes_a_cut_shorter(tools, tmp_path):
    info = _media(tools, tmp_path / "a.mkv", [("green", 10), ("black", 0.5), ("red", 9), ("black", 0.5), ("green", 10)],
                  [(10, -20, -20), (0.5, -96, -96), (9, -20, -20), (0.5, -96, -96), (10, -20, -20)])
    assert fill_gap(tools, info, 9.7, 20.3, "OP") == (9.7, 20.3)


@pytest.mark.parametrize("color", ["green", "black"])
def test_at_the_edges_of_the_file(tools, tmp_path, color):
    info = _media(tools, tmp_path / "a.mkv", [(color, 2), ("red", 8), (color, 2)],
                  [(2, -96, -96), (8, -20, -20), (2, -96, -96)])
    assert fill_gap(tools, info, 2.0, 10.0, "OP") == (0.0, info.duration)
    assert fill_gap(tools, info, 0.0, info.duration, "ED") == (0.0, info.duration)


def test_no_audio(tools, tmp_path):
    path = tmp_path / "mute.mkv"
    run([tools.ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=c=green:s=160x90:d=5", str(path)])
    assert fill_gap(tools, probe(tools, path), 1.0, 2.0, "OP") == (1.0, 2.0)

# ---------------------------------------------------------------- white

NEAR_WHITE = "0xF5F5F5"


@pytest.mark.parametrize("white", ["white", NEAR_WHITE])
def test_white_counts_like_black(tools, tmp_path, white):
    pictures = [("green", 25), (white, 5), ("red", 20), (white, 1), ("blue", 9)]
    info = _media(tools, tmp_path / "a.mkv", pictures, LOUD_60)
    assert fill_gap(tools, info, 30.0, 49.5, "OP") == pytest.approx((25, 51), abs=0.05)
    assert fill_gap(tools, info, 30.0, 49.5, "ED") == pytest.approx((25, 51), abs=0.05)


def test_white_running_into_black_is_one_gap(tools, tmp_path):
    """The end of the opening is found where the white begins, seconds before the black."""
    pictures = [("green", 20), ("white", 2), ("black", 3), ("red", 15), ("white", 4), ("0x808080", 0.25), ("black", 1),
                ("blue", 14.75)]
    info = _media(tools, tmp_path / "a.mkv", pictures, LOUD_60)
    assert fill_gap(tools, info, 25.0, 40.0, "OP") == pytest.approx((20, 45.25), abs=0.05)


def test_a_bright_scene_or_text_on_white_is_not_white(tools, tmp_path):
    text = "white,drawbox=x=40:y=40:w=20:h=6:color=black:t=fill"
    info = _media(tools, tmp_path / "a.mkv", [(text, 20), ("red", 20), ("0xC8C8C8", 20)], LOUD_60)
    assert fill_gap(tools, info, 20.0, 40.0, "ED") == (20.0, 40.0)


def test_two_gaps_with_a_picture_between_stay_two(tools, tmp_path):
    pictures = [("green", 20), ("black", 2), ("blue", 0.25), ("black", 1), ("red", 36.75)]
    info = _media(tools, tmp_path / "a.mkv", pictures, LOUD_60)
    assert fill_gap(tools, info, 23.25, 40.0, "OP")[0] == pytest.approx(22.25, abs=0.05)

CARD = "white,drawbox=x=40:y=40:w=40:h=6:color=black:t=fill"  # 1.7 % of the picture


def test_a_credit_on_white_is_followed_to_its_end(tools, tmp_path):
    """The cut ends in the middle of the opening's last card: seconds before the black."""
    pictures = [("green", 18), ("black", 1), (CARD, 5), ("red", 14), (CARD, 5), ("black", 1), ("blue", 16)]
    info = _media(tools, tmp_path / "a.mkv", pictures, LOUD_60)
    assert fill_gap(tools, info, 22.5, 39.0, "OP") == pytest.approx((18, 44), abs=0.05)


def test_a_card_that_leads_straight_into_a_scene(tools, tmp_path):
    info = _media(tools, tmp_path / "a.mkv", [("green", 19), (CARD, 5), ("red", 14), (CARD, 5), ("blue", 17)], LOUD_60)
    assert fill_gap(tools, info, 22.5, 39.0, "OP") == pytest.approx((19, 43), abs=0.05)


def test_the_episodes_title_card_stays(tools, tmp_path):
    pictures = [("green", 10), (CARD, 5), ("red", 20), (CARD, 5), ("blue", 5), ("red", 5), ("black", 1), (CARD, 5), ("blue", 4)]
    info = _media(tools, tmp_path / "a.mkv", pictures, LOUD_60)
    assert fill_gap(tools, info, 15.0, 35.0, "OP") == (15.0, 35.0)
    assert fill_gap(tools, info, 45.0, 50.0, "OP")[1] == pytest.approx(51, abs=0.05)  # just the black before it
