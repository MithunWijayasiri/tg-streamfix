import pytest

from tg_streamfix import fixes
from tg_streamfix.boxes import Box
from tg_streamfix.errors import StreamfixError
from tg_streamfix.report import Report

SOURCE = [{"codec_type": "video", "duration": "60.0"}, {"codec_type": "audio", "duration": "60.0"}]
START = [Box("moov", 0, 8), Box("mdat", 8, 8)]
END = [Box("mdat", 0, 8), Box("moov", 8, 8)]


def verify(monkeypatch, tmp_path, boxes, streams):
    monkeypatch.setattr(fixes, "read_boxes", lambda path: boxes)
    monkeypatch.setattr(fixes, "read_streams", lambda path, report: streams)
    return fixes.verify(SOURCE, tmp_path / "out.mp4", Report(tmp_path / "sample_a.mp4"))


def test_accepts_reordered_tracks_and_small_duration_change(monkeypatch, tmp_path):
    streams = [SOURCE[1], {"codec_type": "video", "duration": "60.05"}]
    header, _ = verify(monkeypatch, tmp_path, START, streams)
    assert header.at_start


@pytest.mark.parametrize(
    ("boxes", "streams", "message"),
    [
        (END, SOURCE, "not at the start"),
        (START, SOURCE[:1], "0 of 1 audio tracks"),
        (START, [{"codec_type": "video", "duration": "57.2"}, SOURCE[1]], "length of its video changed"),
    ],
    ids=["header-at-end", "lost-track", "one-track-shorter"],
)
def test_rejects_bad_copy(monkeypatch, tmp_path, boxes, streams, message):
    with pytest.raises(StreamfixError, match=message):
        verify(monkeypatch, tmp_path, boxes, streams)
