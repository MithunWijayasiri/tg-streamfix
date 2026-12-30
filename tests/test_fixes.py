import pytest

from tg_streamfix import fixes
from tg_streamfix.detect import Header, Video
from tg_streamfix.errors import StreamfixError
from tg_streamfix.report import Report
from tg_streamfix.tracks import Track

VIDEO = {
    "codec_type": "video",
    "codec_name": "hevc",
    "id": "0x1",
    "duration": "60.0",
    "disposition": {"attached_pic": 0},
}
COVER = {"codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}, "id": "0x0"}
THUMBNAIL = COVER | {"id": "0x2"}  # for chapters: unlike cover art, it has a track
AUDIO = {"codec_type": "audio", "codec_name": "aac", "duration": "60.0"}
FPS_60 = {"r_frame_rate": "60/1", "avg_frame_rate": "60/1"}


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


@pytest.mark.parametrize(
    ("copy", "message"),
    [
        ({"streams": [VIDEO]}, "0 of 1 audio tracks"),
        ({"tracks": [track(timing=((49, 10),)), track("soun", timing=((60, 10),))]}, "does not end where"),
        ({"tracks": [track(timing=((61, 10),)), track("soun", timing=((60, 10),))]}, "does not end where"),
        ({"tracks": [track(timing=((60, 10),), seek_points=1), track("soun", timing=((60, 10),))]}, "seek points"),
    ],
    ids=["track-lost", "too-short", "too-long", "seek-point-lost"],
)
def test_rejects_bad_recovered_copy(tmp_path, copy, message):
    # The video's data runs out 0.6 s in, after 60 samples.
    cut = track()._replace(missing_from=0.6, keys=(1, 30, 90))
    source = video(tmp_path, tracks=[cut, track("soun")])
    with pytest.raises(StreamfixError, match=message):
        fixes.verify_recovery(source, video(tmp_path, **copy))


def test_rejects_recovered_copy_that_lost_implicit_seek_points(tmp_path):
    # Without a table every sample is a seek point.
    cut = track(seek_points=100)._replace(missing_from=0.6)
    source = video(tmp_path, tracks=[cut, track("soun")])
    copy = video(tmp_path, tracks=[track(timing=((60, 10),), seek_points=1), track("soun", timing=((60, 10),))])
    with pytest.raises(StreamfixError, match="seek points"):
        fixes.verify_recovery(source, copy)


def test_rejects_cut_off_copy(monkeypatch, tmp_path):
    copy = [track()._replace(missing_from=0.6), track("soun")]
    with pytest.raises(StreamfixError, match="data is cut off"):
        verify(monkeypatch, tmp_path, tracks=copy)
    with pytest.raises(StreamfixError, match="data is cut off"):
        fixes.verify_recovery(video(tmp_path, tracks=copy), video(tmp_path, tracks=copy))


def test_length_includes_audio_that_outlasts_the_video(tmp_path):
    assert video(tmp_path, tracks=[track(), track("soun", timing=((200, 10),))]).length == 2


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
        ([VIDEO | {"codec_name": "av1"}, AUDIO], "only H.264 or HEVC video with AAC or Opus"),
        ([VIDEO, AUDIO | {"codec_name": "mp3"}], "only H.264 or HEVC video with AAC or Opus"),
    ],
)
def test_retime_refuses_untested_videos(tmp_path, streams, message):
    with pytest.raises(StreamfixError, match=message):
        fixes.retime(video(tmp_path, streams=streams), tmp_path / "out.mp4", Report(tmp_path / "sample_a.mp4"))


def test_rejects_reencoded_copy_with_few_seek_points(tmp_path):
    source = video(tmp_path, streams=[COVER, VIDEO, AUDIO])
    fixes.verify_seek_gap(source, video(tmp_path, tracks=[track("soun", gap=1), track(gap=60)]))
    with pytest.raises(StreamfixError, match="up to 61 frames apart"):
        fixes.verify_seek_gap(source, video(tmp_path, tracks=[track(gap=61)]))


def test_checks_seek_points_of_every_video_track(tmp_path):
    thumbnail, long_gap = track(seek_points=1, gap=1), track(gap=250)
    source = video(tmp_path, streams=[THUMBNAIL, VIDEO, VIDEO], tracks=[thumbnail, long_gap, long_gap])
    fixes.verify_seek_gap(source, video(tmp_path, tracks=[thumbnail, track(gap=60), long_gap]))
    with pytest.raises(StreamfixError, match="up to 61 frames apart"):
        fixes.verify_seek_gap(source, video(tmp_path, tracks=[thumbnail, track(gap=61), long_gap]))
    with pytest.raises(StreamfixError, match="copied video track has 1 of 5 seek points"):
        fixes.verify_seek_gap(source, video(tmp_path, tracks=[thumbnail, track(gap=60), track(seek_points=1)]))


@pytest.mark.parametrize("reencode", [fixes.reencode_cpu, fixes.reencode_gpu])
@pytest.mark.parametrize(
    ("streams", "message"),
    [
        ([AUDIO], "no video track"),
        ([AUDIO, COVER], "no video track"),
        ([VIDEO | {"r_frame_rate": "30/1", "avg_frame_rate": "30/1"}], "already 30 fps"),
        ([VIDEO | {"r_frame_rate": "25/1", "avg_frame_rate": "0/0"}], "already 30 fps"),
        ([VIDEO | FPS_60, AUDIO], "bitrate of the video is unknown"),
        # starts at 30 fps and goes on at 60
        ([VIDEO | {"r_frame_rate": "30/1", "avg_frame_rate": "45/1"}, AUDIO], "bitrate of the video is unknown"),
    ],
)
def test_reencode_refuses(monkeypatch, tmp_path, reencode, streams, message):
    monkeypatch.setattr(fixes, "run", lambda *args: pytest.fail("ran a tool"))
    with pytest.raises(StreamfixError, match=message):
        reencode(video(tmp_path, streams=streams), tmp_path / "out.mp4", Report(tmp_path / "sample_a.mp4"))


@pytest.mark.parametrize("missing", ["ffmpeg", "MP4Box"])
def test_missing_tool_is_not_blamed_on_the_gpu(monkeypatch, tmp_path, missing):
    def find(tool):
        if tool == missing:
            raise StreamfixError(f"{tool} not found.")

    monkeypatch.setattr(fixes, "find", find)
    monkeypatch.setattr(fixes, "run", lambda *args: pytest.fail("ran a tool"))
    source = video(tmp_path, streams=[VIDEO | FPS_60 | {"bit_rate": "1000"}])
    with pytest.raises(StreamfixError, match=f"{missing} not found"):
        fixes.reencode_gpu(source, tmp_path / "out.mp4", Report(source.path))


def test_works_out_missing_video_bitrate(tmp_path):
    source = video(tmp_path, streams=[COVER, VIDEO, AUDIO | {"bit_rate": "1000"}])
    source.path.write_bytes(bytes(75_000))  # 10000 bit/s over 60 s
    assert fixes.video_bitrate(source, VIDEO) == 9000


def test_missing_video_bitrate_leaves_out_other_video_tracks(tmp_path):
    second = VIDEO | {"id": "0x2", "bit_rate": "4000"}
    source = video(tmp_path, streams=[VIDEO, second, AUDIO | {"bit_rate": "1000"}])
    source.path.write_bytes(bytes(75_000))  # 10000 bit/s over 60 s
    assert fixes.video_bitrate(source, VIDEO) == 5000


def test_reencode_skips_cover_art(monkeypatch, tmp_path):
    commands = []
    monkeypatch.setattr(fixes, "find", lambda tool: tool)
    monkeypatch.setattr(fixes, "run", lambda step, tool, args, *unused: commands.append(args))
    source = video(tmp_path, streams=[COVER, VIDEO | FPS_60 | {"bit_rate": "1000"}])
    fixes.reencode_cpu(source, tmp_path / "out.mp4", Report(source.path))
    assert commands[0][commands[0].index("-c:v:1") + 1] == "libx265"
    assert "-c:v:0" not in commands[0]
