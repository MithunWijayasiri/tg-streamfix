import pytest

from tg_streamfix import fixes
from tg_streamfix.detect import Header, Video
from tg_streamfix.errors import StreamfixError
from tg_streamfix.report import Report
from tg_streamfix.tracks import Track

VIDEO = {"codec_type": "video", "codec_name": "hevc", "duration": "60.0", "disposition": {"attached_pic": 0}}
COVER = {"codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}}
AUDIO = {"codec_type": "audio", "codec_name": "aac", "duration": "60.0"}


def track(kind="vide", timing=((100, 10),), offsets=(), start=0, has_cuts=False, seek_points=5, gap=20):
    return Track(kind, 1000, list(timing), list(offsets), start, has_cuts, 1, 1, seek_points, largest_seek_gap=gap)


def video(tmp_path, streams=(VIDEO, AUDIO), tracks=(track(), track("soun")), at_start=True):
    return Video(tmp_path / "sample_a.mp4", Header(8, at_start), list(streams), list(tracks))


def verify(monkeypatch, tmp_path, **copy):
    monkeypatch.setattr(fixes, "read_video", lambda path, report: video(tmp_path, **copy))
    source = video(tmp_path)
    result = fixes.verify(source, tmp_path / "out.mp4", Report(tmp_path / "sample_a.mp4"))
    fixes.verify_seek_points(source, result)
    return result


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
        ({"offsets": [(1, 10), (99, 0)]}, "shown at the same time"),  # 10 ms is within the allowed shift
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
        ([VIDEO | {"codec_name": "av1"}, AUDIO], "only H.264 or HEVC video with AAC"),
        ([VIDEO, AUDIO | {"codec_name": "opus"}], "only H.264 or HEVC video with AAC"),
    ],
)
def test_retime_refuses_untested_videos(tmp_path, streams, message):
    with pytest.raises(StreamfixError, match=message):
        fixes.retime(video(tmp_path, streams=streams), tmp_path / "out.mp4", Report(tmp_path / "sample_a.mp4"))


def test_rejects_reencoded_copy_with_few_seek_points(tmp_path):
    fixes.verify_seek_gap(video(tmp_path, tracks=[track("soun", gap=1), track(gap=60)]))
    with pytest.raises(StreamfixError, match="up to 61 frames apart"):
        fixes.verify_seek_gap(video(tmp_path, tracks=[track(gap=61)]))


@pytest.mark.parametrize(
    ("streams", "message"),
    [
        ([AUDIO], "no video track"),
        ([AUDIO, COVER], "no video track"),
        ([VIDEO | {"r_frame_rate": "30/1", "avg_frame_rate": "30/1"}], "already 30 fps"),
        ([VIDEO | {"r_frame_rate": "60/1"}, AUDIO], "bitrate of the video is unknown"),
        # starts at 30 fps and goes on at 60
        ([VIDEO | {"r_frame_rate": "30/1", "avg_frame_rate": "45/1"}, AUDIO], "bitrate of the video is unknown"),
    ],
)
def test_reencode_refuses(tmp_path, streams, message):
    with pytest.raises(StreamfixError, match=message):
        fixes.reencode_cpu(video(tmp_path, streams=streams), tmp_path / "out.mp4", Report(tmp_path / "sample_a.mp4"))


def test_works_out_missing_video_bitrate(tmp_path):
    source = video(tmp_path, streams=[COVER, VIDEO, AUDIO | {"bit_rate": "1000"}])
    source.path.write_bytes(bytes(75_000))  # 10000 bit/s over 60 s
    assert fixes.video_bitrate(source, VIDEO) == 9000


def test_reencode_skips_cover_art(monkeypatch, tmp_path):
    commands = []
    monkeypatch.setattr(fixes, "find", lambda tool: tool)
    monkeypatch.setattr(fixes, "run", lambda step, tool, args, *unused: commands.append(args))
    source = video(tmp_path, streams=[COVER, VIDEO | {"r_frame_rate": "60/1", "bit_rate": "1000"}])
    fixes.reencode_cpu(source, tmp_path / "out.mp4", Report(source.path))
    assert commands[0][commands[0].index("-c:v:1") + 1] == "libx265"
    assert "-c:v:0" not in commands[0]
