import pytest

from fixtures import make_color_video
from oped.media import FfmpegError
from oped.thumbs import THUMB_HEIGHT, load_order, thumb_times, thumbnail


def test_thumb_times_are_slot_centres():
    assert thumb_times(100, 4) == [12.5, 37.5, 62.5, 87.5]
    assert thumb_times(0, 4) == []


def test_load_order_spreads_first_and_covers_all():
    order = load_order(24)
    assert sorted(order) == list(range(24))
    assert order[:6] == [0, 4, 8, 12, 16, 20]  # the whole episode is sketched early


def test_thumbnail_is_the_frame_at_that_time(tools, tmp_path):
    from PySide6.QtGui import QImage

    v = make_color_video(tools, tmp_path / "[Sub] Show's 進撃 - 01.mkv", [("red", 6), ("blue", 6)])
    for t, channel in ((3.0, "red"), (9.0, "blue")):
        img = QImage.fromData(thumbnail(tools, v, t))
        assert img.height() == THUMB_HEIGHT and img.width() > img.height()
        c = img.pixelColor(img.width() // 2, img.height() // 2)
        assert getattr(c, channel)() > 200 and c.green() < 60
    with pytest.raises(FfmpegError):
        thumbnail(tools, v, 500.0)  # past the end: no frame


def test_exact_thumbnail_is_not_the_keyframe_before(tools, tmp_path):
    """Zoomed in, a picture stands for a few seconds: the keyframe before may be another scene."""
    from PySide6.QtGui import QImage

    v = make_color_video(tools, tmp_path / "long gop.mkv", [("red", 6), ("blue", 6)], gop=1000)
    img = QImage.fromData(thumbnail(tools, v, 9.0, exact=True))
    c = img.pixelColor(img.width() // 2, img.height() // 2)
    assert c.blue() > 200 and c.red() < 60
