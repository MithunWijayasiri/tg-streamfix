import pytest

from tg_streamfix.errors import StreamfixError
from tg_streamfix.report import Report
from tg_streamfix.tools import run


@pytest.mark.parametrize(
    ("tool", "message"), [("ffmpeg", "winget install"), ("ffprobe", "winget install"), ("MP4Box", "gpac.io")]
)
def test_missing_tool(monkeypatch, tmp_path, tool, message):
    monkeypatch.setattr("shutil.which", lambda *args, **kwargs: None)
    with pytest.raises(StreamfixError, match=message):
        run("Reading streams", tool, [], Report(tmp_path / "sample_a.mp4"))
