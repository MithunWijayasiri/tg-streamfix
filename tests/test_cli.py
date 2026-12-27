import shutil
import subprocess

import pytest

from tg_streamfix.cli import main


def run(monkeypatch, path) -> int:
    monkeypatch.setattr("sys.argv", ["tg-streamfix", str(path)])
    return main()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg not installed")
@pytest.mark.parametrize(
    ("flags", "position", "result"),
    [
        ([], "at end", "Needs      Fix 1"),
        (["-movflags", "+faststart"], "at start", "Result     No known issue found."),
    ],
)
def test_real_video(monkeypatch, tmp_path, capsys, flags, position, result):
    path = tmp_path / "sample a & 100%.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=30:duration=1"]
        + ["-f", "lavfi", "-i", "sine=duration=1", "-c:v", "mpeg4", "-c:a", "aac", *flags, str(path)],
        check=True,
    )
    assert run(monkeypatch, path) == 0
    out = capsys.readouterr().out
    assert position in out
    assert "MPEG4, 30 fps, AAC" in out
    assert result in out


@pytest.mark.parametrize(
    ("name", "message"),
    [("sample_a.mkv", "Unsupported file type"), ("sample_a.mp4", "Not a valid MP4")],
)
def test_bad_file(monkeypatch, tmp_path, capsys, name, message):
    path = tmp_path / name
    path.write_bytes(b"not a video at all")
    assert run(monkeypatch, path) == 1
    assert message in capsys.readouterr().err


def test_missing_file(monkeypatch, tmp_path, capsys):
    assert run(monkeypatch, tmp_path / "sample_a.mp4") == 1
    assert "File not found" in capsys.readouterr().err
