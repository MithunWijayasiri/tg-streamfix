import pytest

from tg_streamfix import fixes
from tg_streamfix.detect import Header, Video
from tg_streamfix.errors import StreamfixError
from tg_streamfix.report import Report
from tg_streamfix.tracks import Track

VIDEO = {"codec_type": "video", "codec_name": "hevc", "duration": "60.0"}
AUDIO = {"codec_type": "audio", "codec_name": "aac", "duration": "60.0"}


def track(kind="vide", timing=((100, 10),), offsets=(), start=0, has_cuts=False, seek_points=5):
    return Track(kind, 1000, list(timing), list(offsets), start, has_cuts, 1, 1, seek_points, largest_seek_gap=20)


def video(tmp_path, streams=(VIDEO, AUDIO), tracks=(track(), track("soun")), at_start=True):
    return Video(tmp_path / "sample_a.mp4", Header(8, at_start), list(streams), list(tracks))


def verify(monkeypatch, tmp_path, **copy):
    monkeypatch.setattr(fixes, "read_video", lambda path, report: video(tmp_path, **copy))
    return fixes.verify(video(tmp_path), tmp_path / "out.mp4", Report(tmp_path / "sample_a.mp4"))


def test_accepts_reordered_tracks_and_small_duration_change(monkeypatch, tmp_path):
    copy = verify(monkeypatch, tmp_path, streams=[AUDIO, VIDEO | {"duration": "60.05"}])
    assert copy.header.at_start


@pytest.mark.parametrize(
    ("copy", "message"),
    [
        ({"at_start": False}, "not at the start"),
        ({"streams": [VIDEO]}, "0 of 1 audio tracks"),
        ({"streams": [VIDEO | {"duration": "57.2"}, AUDIO]}, "length of its video changed"),
        ({"tracks": [track(seek_points=1), track("soun")]}, "1 of 5 seek points"),
    ],
    ids=["header-at-end", "lost-track", "one-track-shorter", "lost-seek-points"],
)
def test_rejects_bad_copy(monkeypatch, tmp_path, copy, message):
    with pytest.raises(StreamfixError, match=message):
        verify(monkeypatch, tmp_path, **copy)


@pytest.mark.parametrize(
    ("changed", "message"),
    [
        ({"timing": [(50, 12), (50, 8)]}, "timing moved"),  # same length, but 0.1 s off in the middle
        ({"offsets": [(100, 100)]}, "timing moved"),
        ({"start": 0.1}, "timing moved"),
        ({"has_cuts": True}, "cuts in its edit list"),
        ({"timing": [(99, 10)]}, "data is missing"),
    ],
)
def test_rejects_changed_timing(tmp_path, changed, message):
    copy = video(tmp_path, tracks=[track(**changed), track("soun")])
    with pytest.raises(StreamfixError, match=message):
        fixes.verify_timing(video(tmp_path), copy, Report(tmp_path / "sample_a.mp4"))


@pytest.mark.parametrize(
    ("streams", "message"),
    [
        ([VIDEO, AUDIO, AUDIO], "exactly one video and one audio"),
        ([VIDEO], "exactly one video and one audio"),
        ([VIDEO | {"codec_name": "h264"}, AUDIO], "only HEVC video with AAC"),
        ([VIDEO, AUDIO | {"codec_name": "opus"}], "only HEVC video with AAC"),
    ],
)
def test_retime_refuses_untested_videos(tmp_path, streams, message):
    with pytest.raises(StreamfixError, match=message):
        fixes.retime(video(tmp_path, streams=streams), tmp_path / "out.mp4", Report(tmp_path / "sample_a.mp4"))
