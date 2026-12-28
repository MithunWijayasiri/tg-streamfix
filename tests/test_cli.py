import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from tg_streamfix.boxes import read_boxes
from tg_streamfix import cli, fixes
from tg_streamfix.cli import FIXES, main
from tg_streamfix.detect import Action, find_header
from tg_streamfix.errors import StreamfixError
from tg_streamfix.fixes import interleave
from tg_streamfix.report import Report
from tg_streamfix.tools import GPAC_FOLDER
from tg_streamfix.tracks import read_tracks


def run(monkeypatch, path, *options) -> int:
    monkeypatch.setattr("sys.argv", ["tg-streamfix", str(path), *options])
    return main()


needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="FFmpeg or ffprobe not installed",
)


needs_mp4box = pytest.mark.skipif(
    shutil.which("MP4Box") is None and shutil.which("MP4Box", path=GPAC_FOLDER) is None,
    reason="MP4Box not installed",
)

NAME = "sample #1 é & 100%.mp4"


def make_video(folder, *flags):
    path = folder / NAME
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=30:duration=5"]
        + ["-f", "lavfi", "-i", "sine=duration=5", "-map", "0", "-map", "1", "-map", "1"]
        + ["-c:v", "mpeg4", "-c:a", "aac", "-metadata", "title=private title", *flags, str(path)],
        check=True,
    )
    return path


def header_size(path) -> int:
    return find_header(read_boxes(path)).size


@pytest.mark.parametrize(
    ("frozen", "terminal", "window", "processes", "waits"),
    [
        (True, True, 1, 2, True),
        (True, True, 1, 3, False),
        (True, True, 1, 0, False),
        (True, True, 0, 2, False),
        (True, False, 1, 2, False),
        (False, True, 1, 2, False),
    ],
    ids=["own-window", "from-terminal", "no-console", "hidden-console", "piped", "not-the-exe"],
)
def test_own_window(monkeypatch, frozen, terminal, window, processes, waits):
    stream = SimpleNamespace(isatty=lambda: terminal)
    kernel32 = SimpleNamespace(GetConsoleWindow=lambda: window, GetConsoleProcessList=lambda *args: processes)
    monkeypatch.setattr("sys.frozen", frozen, raising=False)
    monkeypatch.setattr("sys.stdin", stream)
    monkeypatch.setattr("sys.stdout", stream)
    monkeypatch.setattr(cli.ctypes, "windll", SimpleNamespace(kernel32=kernel32), raising=False)
    assert cli.own_window() is waits


def test_closed_stdin_is_not_own_window(monkeypatch):
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr("sys.stdin", None)
    assert cli.own_window() is False


@pytest.mark.parametrize(
    ("args", "error", "code", "message"),
    [
        ([], None, 2, "required: video"),
        (["sample_a.mp4"], None, 1, "File not found."),
        (["sample_a.mp4"], RuntimeError("boom"), 1, "RuntimeError: boom"),
    ],
    ids=["no-video", "failure", "crash"],
)
def test_own_window_waits(monkeypatch, capsys, args, error, code, message):
    def crash(*unused):
        raise error

    seen = []
    monkeypatch.setattr(cli, "own_window", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: seen.append((prompt, capsys.readouterr().err)))
    monkeypatch.setattr("sys.argv", ["tg-streamfix", *args])
    if error:
        monkeypatch.setattr(cli, "handle", crash)
    try:
        result = main()
    except SystemExit as stop:
        result = stop.code
    [(prompt, err)] = seen
    assert result == code
    assert "Press Enter to close." in prompt
    assert message in err


@needs_ffmpeg
def test_nothing_to_fix(monkeypatch, tmp_path, capsys, reports):
    path = make_video(tmp_path, "-movflags", "+faststart")
    assert run(monkeypatch, path) == 0
    out = capsys.readouterr().out
    assert "at start" in out
    assert "MPEG4, 30 fps, AAC" in out
    assert "Result     No known issue found." in out
    assert r"reports\report-1.txt" in out
    assert list(tmp_path.iterdir()) == [path]
    assert "No known issue found" in (reports / "report-1.txt").read_text("utf-8")


@needs_ffmpeg
def test_check_writes_no_video(monkeypatch, tmp_path, capsys):
    path = make_video(tmp_path)
    assert run(monkeypatch, path, "--check") == 0
    assert "Result     The header is at the end. Run again without --check" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == [path]


@needs_ffmpeg
def test_json(monkeypatch, tmp_path, capsys):
    path = make_video(tmp_path)
    assert run(monkeypatch, path, "--json") == 0
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert captured.err == ""
    assert result["cause"] == "header_at_end"
    assert result["fix"] == "Fix 1"
    assert result["output"] == str(tmp_path / f"{path.stem}_fixed.mp4")
    assert result["error"] is None
    assert result["notes"] == [
        "Header position may not be the cause. If the copy won't play either, it is something else."
    ]
    assert [t["kind"] for t in result["tracks"]] == ["vide", "soun", "soun"]
    assert not result["header"]["at_start"]
    assert result["copy"]["header"]["at_start"]
    assert "private title" not in captured.out


def test_json_failure(monkeypatch, tmp_path, capsys, reports):
    assert run(monkeypatch, tmp_path / "sample_a.mp4", "--json") == 1
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert captured.err == ""
    assert (result["error"], result["header"]) == ("File not found.", None)
    assert result["report"] == str(reports / "report-1.txt")


def test_json_without_reports_folder(monkeypatch, tmp_path, capsys):
    path = tmp_path / "sample_a.mp4"
    path.write_bytes(b"\0\0\0\x08moov\0\0\0\x08mdat")
    monkeypatch.setattr("tg_streamfix.detect.read_streams", lambda *args: [])
    monkeypatch.setattr("tg_streamfix.detect.read_tracks", lambda *args: [])
    monkeypatch.setenv("LOCALAPPDATA", str(path))
    with pytest.raises(OSError):
        run(monkeypatch, path, "--json")
    result = json.loads(capsys.readouterr().out)
    assert result["header"]["at_start"]
    assert result["error"]


def test_json_crash(monkeypatch, tmp_path, capsys):
    def crash(*unused):
        raise ZeroDivisionError("boom")

    monkeypatch.setattr("tg_streamfix.cli.process", crash)
    with pytest.raises(ZeroDivisionError):
        run(monkeypatch, tmp_path / "sample_a.mp4", "--json")
    assert json.loads(capsys.readouterr().out)["error"] == "ZeroDivisionError('boom')"


@needs_ffmpeg
def test_fix_1(monkeypatch, tmp_path, capsys, reports):
    path = make_video(tmp_path)
    original = path.read_bytes()
    assert run(monkeypatch, path) == 0
    assert run(monkeypatch, path) == 0
    out = capsys.readouterr().out
    assert "Fix 1      move header to start... 0.0 MB, OK" in out
    fixed = [tmp_path / f"{path.stem}_fixed.mp4", tmp_path / f"{path.stem}_fixed_2.mp4"]
    assert all(f"Saved      {f.name}" in out for f in fixed)
    assert sorted(tmp_path.iterdir()) == sorted([path, *fixed])
    assert all(find_header(read_boxes(f)).at_start for f in fixed)
    assert path.read_bytes() == original
    assert not reports.exists()


@needs_ffmpeg
@needs_mp4box
def test_fix_2(monkeypatch, tmp_path, capsys):
    path = make_video(tmp_path)
    original = path.read_bytes()
    limit = header_size(path)
    monkeypatch.setattr("tg_streamfix.detect.HEADER_LIMIT", limit)
    assert run(monkeypatch, path) == 0
    assert "Fix 2      regroup... 0.0 MB, OK" in capsys.readouterr().out
    fixed = tmp_path / f"{path.stem}_fixed.mp4"
    assert header_size(fixed) < limit
    assert path.read_bytes() == original


def make_uneven_video(folder):
    """HEVC and AAC where every second frame is 1 ms late, with open GOP seek points."""
    even, path = folder / "even.mp4", folder / NAME
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=60000/1001:duration=5"]
        + ["-f", "lavfi", "-i", "sine=duration=5", "-c:v", "libx265", "-preset", "ultrafast"]
        + ["-x265-params", "log-level=error:keyint=30:bframes=3:open-gop=1", "-c:a", "aac", str(even)],
        check=True,
    )
    late = r"setts=pts=PTS+mod(N\,2)*90:dts=DTS+mod(N\,2)*90"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(even), "-c", "copy", "-video_track_timescale", "90000"]
        + ["-bsf:v", late, str(path)],
        check=True,
    )
    even.unlink()
    return path


@needs_ffmpeg
@needs_mp4box
def test_fix_3(monkeypatch, tmp_path, tmp_path_factory, capsys):
    path = make_uneven_video(tmp_path)
    original = path.read_bytes()
    regrouped = tmp_path_factory.mktemp("regrouped") / "out.mp4"
    interleave(path, regrouped, Report(path))
    monkeypatch.setattr("tg_streamfix.detect.HEADER_LIMIT", header_size(regrouped))
    assert run(monkeypatch, path) == 0
    out = capsys.readouterr().out
    assert "Fix 2      regroup... 0.0 MB, still too big\nFix 3      retime... 0.0 MB, OK" in out
    assert "Check      Audio sync" in out

    fixed = tmp_path / f"{path.stem}_fixed.mp4"
    assert sorted(tmp_path.iterdir()) == sorted([path, fixed])
    before, after = (next(t for t in read_tracks(p, read_boxes(p)) if t.kind == "vide") for p in (path, fixed))
    assert len(before.timing) > 200
    assert after.timescale == 60000
    assert after.timing[0][1] == 1001
    assert len(after.timing) <= 2  # the last frame may differ
    assert after.seek_points == before.seek_points > 1
    assert path.read_bytes() == original


@needs_ffmpeg
@needs_mp4box
def test_30fps_on_cpu(monkeypatch, tmp_path, capsys):
    path = make_uneven_video(tmp_path)
    original = path.read_bytes()
    assert run(monkeypatch, path, "--30fps", "--cpu") == 0
    assert "30 fps     re-encode, this can take long... 0.0 MB, OK" in capsys.readouterr().out
    fixed = tmp_path / f"{path.stem}_30fps.mp4"
    assert sorted(tmp_path.iterdir()) == sorted([path, fixed])
    track = next(t for t in read_tracks(fixed, read_boxes(fixed)) if t.kind == "vide")
    assert track.summary()["samples"] == pytest.approx(150, abs=1)
    assert track.timing[0][1] / track.timescale == pytest.approx(1001 / 30000)
    assert track.seek_points >= 3
    assert path.read_bytes() == original


@needs_ffmpeg
@needs_mp4box
def test_30fps_without_gpu(monkeypatch, tmp_path, capsys):
    def fail(step, *args):
        assert step == "Checking the GPU"
        raise StreamfixError(f"{step} failed.")

    path = make_video(tmp_path, "-r", "60")
    monkeypatch.setattr(fixes, "run", fail)
    assert run(monkeypatch, path, "--30fps") == 1
    assert "GPU encoding not available" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("options", [["--cpu"], ["--check", "--30fps"]])
def test_bad_options(monkeypatch, tmp_path, options):
    with pytest.raises(SystemExit) as stop:
        run(monkeypatch, tmp_path / "sample_a.mp4", *options)
    assert stop.value.code == 2


@needs_ffmpeg
@needs_mp4box
def test_still_too_big(monkeypatch, tmp_path, capsys, reports):
    path = make_video(tmp_path)
    monkeypatch.setattr("tg_streamfix.detect.HEADER_LIMIT", 100)
    assert run(monkeypatch, path) == 1
    captured = capsys.readouterr()
    assert "still too big" in captured.out
    assert "Failed     Cannot rebuild safely: it needs exactly one video and one audio track." in captured.err
    assert list(tmp_path.iterdir()) == [path]
    report = (reports / "report-1.txt").read_text("utf-8")
    assert "MP4Box" in report
    for private in (path.stem, str(tmp_path), tmp_path.as_posix(), "private title"):
        assert private not in report


@needs_ffmpeg
def test_fix_fails(monkeypatch, tmp_path, capsys, reports):
    def fail(source, target, report):
        target.write_bytes(b"partial")
        raise StreamfixError("Moving the header failed.")

    path = make_video(tmp_path)
    monkeypatch.setitem(FIXES, Action.FASTSTART, [("Fix 1", "move header to start", fail)])
    assert run(monkeypatch, path) == 1
    assert "move header to start... failed" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == [path]
    assert "Failed: Moving the header failed." in (reports / "report-1.txt").read_text("utf-8")


@pytest.mark.parametrize(
    ("name", "message"),
    [("sample_a.mkv", "Unsupported file type"), ("sample_a.mp4", "Not a valid MP4")],
)
def test_bad_file(monkeypatch, tmp_path, capsys, name, message):
    path = tmp_path / name
    path.write_bytes(b"not a video at all")
    assert run(monkeypatch, path) == 1
    assert message in capsys.readouterr().err


@needs_ffmpeg
def test_no_streams(monkeypatch, tmp_path, capsys):
    path = tmp_path / "sample_a.mp4"
    path.write_bytes(b"\0\0\0\x08moov\0\0\0\x08mdat")
    assert run(monkeypatch, path) == 1
    assert "no video or audio found" in capsys.readouterr().err


def test_unreadable_file(monkeypatch, tmp_path, capsys):
    def deny(path):
        raise PermissionError("Permission denied")

    path = tmp_path / "sample_a.mp4"
    path.touch()
    monkeypatch.setattr("tg_streamfix.detect.read_boxes", deny)
    assert run(monkeypatch, path) == 1
    assert "Permission denied" in capsys.readouterr().err


def test_missing_file(monkeypatch, tmp_path, capsys):
    assert run(monkeypatch, tmp_path / "sample_a.mp4") == 1
    assert "File not found" in capsys.readouterr().err
