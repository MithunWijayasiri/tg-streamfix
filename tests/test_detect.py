import pytest

from tg_streamfix.boxes import Box
from tg_streamfix.detect import (
    HEADER_LIMIT,
    Action,
    Header,
    decide,
    describe_boxes,
    describe_streams,
    find_header,
)
from tg_streamfix.errors import StreamfixError


@pytest.mark.parametrize(
    ("size", "at_start", "no_length", "action"),
    [
        (HEADER_LIMIT - 1, True, False, Action.NONE),
        (HEADER_LIMIT - 1, False, False, Action.FASTSTART),
        (HEADER_LIMIT, True, False, Action.REGROUP),
        (HEADER_LIMIT, False, False, Action.REGROUP),
        (HEADER_LIMIT - 1, True, True, Action.FASTSTART),
        (HEADER_LIMIT, True, True, Action.REGROUP),
    ],
)
def test_decide(size, at_start, no_length, action):
    assert decide(Header(size, at_start), no_length) is action


def test_header_position():
    assert find_header([Box("moov", 0, 8), Box("mdat", 8, 8)]) == Header(8, True)
    assert find_header([Box("mdat", 0, 8), Box("moov", 8, 8)]) == Header(8, False)


@pytest.mark.parametrize("only", ["moov", "mdat"])
def test_missing_box(only):
    with pytest.raises(StreamfixError, match="missing"):
        find_header([Box(only, 0, 8)])


def test_describe_boxes_counts_fragments_and_cuts_list():
    text = describe_boxes([Box("moof", 0, 8), Box("mdat", 8, 8)] * 100)
    assert text.startswith("Boxes: 200, fragments (moof): 100")
    assert len(text.splitlines()) == 51


def test_describe_streams():
    video = {"codec_type": "video", "codec_name": "hevc", "pix_fmt": "yuv420p10le", "avg_frame_rate": "60000/1001"}
    cover = {"codec_type": "video", "codec_name": "mjpeg", "avg_frame_rate": "0/0"}
    audio = {"codec_type": "audio", "codec_name": "opus", "avg_frame_rate": "0/0"}
    data = {"codec_type": "data", "avg_frame_rate": "0/0"}
    streams = [s | {"disposition": {"attached_pic": int(s is cover)}} for s in (video, cover, audio, data)]
    assert describe_streams(streams) == "HEVC 10-bit, 59.94 fps, Opus"
