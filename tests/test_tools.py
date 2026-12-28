import io
import shutil
import sys

import pytest

from tg_streamfix import tools
from tg_streamfix.errors import StreamfixError
from tg_streamfix.report import Report
from tg_streamfix.tools import GPAC_FOLDER, read_percent, run, status


class Terminal(io.StringIO):
    def isatty(self):
        return True


@pytest.mark.parametrize(
    ("tool", "text", "percent"),
    [
        ("ffmpeg", "out_time_us=15000000\n", 25),
        ("ffmpeg", "out_time_us=61000000\n", 100),
        ("ffmpeg", "out_time_us=N/A\n", None),
        ("ffmpeg", "out_time=00:00:15.000000\n", None),
        ("MP4Box", "ISO File Writing: |===                 | (15/100)\n", 15),
        ("MP4Box", "1.000 secs Interleaving\n", None),
    ],
)
def test_read_percent(tool, text, percent):
    assert read_percent(tool, text, 60) == percent


def test_interrupted_tool_is_gone(monkeypatch, tmp_path):
    started = []

    def interrupt(process):
        started.append(process)
        raise KeyboardInterrupt

    monkeypatch.setattr("tg_streamfix.tools.find", lambda tool: sys.executable)
    monkeypatch.setattr("subprocess.Popen.communicate", interrupt)
    with pytest.raises(KeyboardInterrupt):
        run("Testing", "ffprobe", ["-c", "import time; time.sleep(60)"], Report(tmp_path / "sample_a.mp4"))
    assert started[0].returncode is not None


def test_status_replaces_its_text_and_removes_it(monkeypatch):
    out = Terminal()
    monkeypatch.setattr("sys.stdout", out)
    with status() as show:
        show("12%")
        show("12%")
        show("9")
    back = "\b\b\b"
    assert out.getvalue() == f"12%{back}   {back}9\b \b"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg not installed")
def test_progress_stays_out_of_the_report(monkeypatch, tmp_path):
    out = Terminal()
    monkeypatch.setattr("sys.stdout", out)
    report = Report(tmp_path / "sample_a.mp4")
    args = ["-v", "warning", "-f", "lavfi", "-i", "testsrc=size=64x64:duration=5", "-f", "null", "-"]
    assert run("Testing", "ffmpeg", args, report, length=5) == ""
    assert "finishing..." in out.getvalue()
    assert "out_time" not in report.save().read_text("utf-8")


@pytest.mark.skipif(
    shutil.which("ffmpeg") is None
    or (shutil.which("MP4Box") is None and shutil.which("MP4Box", path=GPAC_FOLDER) is None),
    reason="FFmpeg or MP4Box not installed",
)
def test_mp4box_progress_stays_out_of_the_report(monkeypatch, tmp_path):
    out = Terminal()
    monkeypatch.setattr("sys.stdout", out)
    video, copy = tmp_path / "sample_a.mp4", tmp_path / "out.mp4"
    report = Report(video)
    run("Testing", "ffmpeg", ["-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x64:duration=5", str(video)], report)
    run("Testing", "MP4Box", ["-inter", "1000", str(video), "-out", str(copy)], report)
    assert "finishing..." in out.getvalue()
    text = report.save().read_text("utf-8")
    assert "Interleaving" not in text
    assert "ISO File Writing" not in text


@pytest.mark.parametrize(
    ("tool", "message"), [("ffmpeg", "winget install"), ("ffprobe", "winget install"), ("MP4Box", "gpac.io")]
)
def test_missing_tool(monkeypatch, tmp_path, tool, message):
    monkeypatch.setattr("shutil.which", lambda *args, **kwargs: None)
    with pytest.raises(StreamfixError, match=message):
        run("Reading streams", tool, [], Report(tmp_path / "sample_a.mp4"))


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg not installed")
def test_screen_gets_the_progress(monkeypatch, tmp_path, capsys):
    seen = []

    class Recorder(tools.Screen):
        def progress(self, text, percent):
            seen.append((text, percent))

    monkeypatch.setattr(tools, "screen", Recorder())
    args = ["-v", "error", "-re", "-f", "lavfi", "-i", "testsrc=size=64x64:duration=2", "-f", "null", "-"]
    run("Testing", "ffmpeg", args, Report(tmp_path / "sample_a.mp4"), length=2)
    assert any(percent is not None and 0 < percent < 99 for _, percent in seen)
    assert ("finishing...", None) in seen
    assert capsys.readouterr().out == ""
