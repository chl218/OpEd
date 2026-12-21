import pytest

from oped.progress import Progress, time_left_text


def test_fraction_weighs_the_files():
    p = Progress({"a": 3.0, "b": 1.0}, now=0)
    p.update("a", 0.5, now=1)
    assert p.fraction == pytest.approx(0.375) and p.position("a") == 1 and p.total == 2
    p.update("b", 0.0, now=2)  # a stopped early (it failed): it is over all the same
    assert p.fraction == pytest.approx(0.75) and p.position("b") == 2
    p.update("b", 1.0, now=3)
    assert p.fraction == pytest.approx(1.0)


def test_time_left_follows_the_recent_pace_and_counts_down():
    p = Progress({"a": 1.0}, now=0)
    assert p.time_left(now=1) is None  # nothing to go by yet
    p.update("a", 0.01, now=1)
    assert p.time_left(now=1) is None  # too early
    for s in range(2, 101):
        p.update("a", s / 200, now=s)
    assert p.time_left(now=100) == pytest.approx(100, rel=0.02)
    assert p.time_left(now=110) == pytest.approx(90, rel=0.02)  # no news: the clock runs on
    assert p.time_left(now=1000) == 0
    for s in range(101, 161):
        p.update("a", 0.5 + (s - 100) / 400, now=s)  # half as fast
    assert p.time_left(now=160) == pytest.approx(140, rel=0.02)


def test_no_work_and_unknown_names_do_no_harm():
    p = Progress({}, now=0)
    p.update("x", 0.5, now=5)
    assert p.fraction == 0 and p.time_left(now=5) is None


@pytest.mark.parametrize("s,text", [
    (None, "Estimating time left…"), (0, "Less than 10 s left"), (9, "Less than 10 s left"),
    (31, "About 40 s left"), (59, "About 1 min left"), (61, "About 2 min left"), (150, "About 3 min left"),
    (3599, "About 1 h left"), (3700, "About 1 h 2 min left"),
])
def test_time_left_text(s, text):
    assert time_left_text(s) == text
