import _winapi
import json
import shutil
import signal
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tg_streamfix.boxes import read_boxes
from tg_streamfix import cli, fixes, window
from tg_streamfix.cli import FIXES, main
from tg_streamfix.detect import Action, Header, Video, find_header, read_video
from tg_streamfix.errors import StreamfixError
from tg_streamfix.fixes import interleave
from tg_streamfix.report import Report
from tg_streamfix.tools import GPAC_FOLDER, MISSING
from tg_streamfix.tracks import Track, read_tracks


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


def test_window_applies_its_options_to_every_video(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "handle", lambda path, args, result: seen.append((path.name, args.check)))
    monkeypatch.setattr(cli, "own_window", lambda: True)
    monkeypatch.setattr(window, "read_console", lambda: iter([]))
    monkeypatch.setattr(window, "CLOSE_AFTER", 0)
    monkeypatch.setattr("sys.argv", ["tg-streamfix", "--check", r"C:\sample_a.mp4", r"C:\sample_b.mp4"])
    assert main() == 0
    assert seen == [("sample_a.mp4", True), ("sample_b.mp4", True)]


def test_temporary_folder_waits_for_a_locked_file(monkeypatch, tmp_path):
    remove, attempts = shutil.rmtree, []

    def locked_once(folder):
        attempts.append(folder)
        if len(attempts) == 1:
            raise PermissionError
        remove(folder)

    monkeypatch.setattr("shutil.rmtree", locked_once)
    with pytest.raises(KeyboardInterrupt):
        with cli.temporary_folder(tmp_path, {"notes": []}) as folder:
            Path(folder, "out.mp4").write_bytes(b"partial")
            raise KeyboardInterrupt
    assert len(attempts) == 2
    assert list(tmp_path.iterdir()) == []


def locked(folder):
    raise PermissionError("locked")


def test_folder_that_stays_locked_does_not_hide_ctrl_c(monkeypatch, tmp_path):
    monkeypatch.setattr("shutil.rmtree", locked)
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    result: dict = {"notes": []}
    with pytest.raises(KeyboardInterrupt):
        with cli.temporary_folder(tmp_path, result) as folder:
            raise KeyboardInterrupt
    assert folder.name in result["notes"][0]


@needs_ffmpeg
def test_folder_that_stays_locked_does_not_fail_a_saved_copy(monkeypatch, tmp_path, capsys):
    path = make_video(tmp_path)
    monkeypatch.setattr("shutil.rmtree", locked)
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    assert run(monkeypatch, path, "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert result["error"] is None
    assert Path(result["output"]).is_file()
    assert "Could not remove the temporary folder" in result["notes"][0]


def test_second_ctrl_c_does_not_stop_the_cleanup(monkeypatch, tmp_path):
    remove = shutil.rmtree

    def interrupted(folder):
        signal.raise_signal(signal.SIGINT)
        remove(folder)

    monkeypatch.setattr("shutil.rmtree", interrupted)
    handler = signal.getsignal(signal.SIGINT)
    with pytest.raises(KeyboardInterrupt):
        with cli.temporary_folder(tmp_path, {"notes": []}) as folder:
            Path(folder, "out.mp4").write_bytes(b"partial")
            raise KeyboardInterrupt
    assert list(tmp_path.iterdir()) == []
    assert signal.getsignal(signal.SIGINT) is handler


@needs_ffmpeg
def test_piped_output_has_no_progress(monkeypatch, tmp_path, capsys):
    path = make_video(tmp_path)
    assert run(monkeypatch, path) == 0
    out = capsys.readouterr().out
    assert out.startswith("Checking   header ")
    assert "Fix 1      move header to start... 0.0 MB, OK\n" in out
    # The name of the video holds a %, but it is in the "Saved" line only.
    before_saved = out.split("Saved")[0]
    assert not any(s in before_saved for s in ("\b", "%", "reading the video", "checking the copy"))


@needs_ffmpeg
def test_nothing_to_fix(monkeypatch, tmp_path, capsys):
    path = make_video(tmp_path, "-movflags", "+faststart")
    assert run(monkeypatch, path) == 0
    out = capsys.readouterr().out
    assert "at start" in out
    assert "MPEG4, 30 fps, AAC" in out
    assert "Result     No known issue found." in out
    report = tmp_path / f"{path.stem}_report.txt"
    assert f"Report     {report}" in out
    assert sorted(tmp_path.iterdir()) == sorted([path, report])
    assert "No known issue found" in report.read_text("utf-8")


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
    assert result["output"] == str(tmp_path / f"{path.stem}_streamfix.mp4")
    assert result["error"] is None
    assert result["notes"] == [
        "Header position may not be the cause. If the copy won't play either, it is something else."
    ]
    assert [t["kind"] for t in result["tracks"]] == ["vide", "soun", "soun"]
    assert not result["header"]["at_start"]
    assert result["copy"]["header"]["at_start"]
    assert "private title" not in captured.out


@needs_ffmpeg
def test_json_keeps_why_fix_2_failed(monkeypatch, tmp_path, capsys):
    def fail(*unused):
        raise StreamfixError("Regrouping failed.")

    path = make_video(tmp_path)
    monkeypatch.setattr(cli, "find", lambda tool: tool)
    monkeypatch.setattr(cli, "regroup", fail)
    steps = [("Fix 2", "regroup", fail), ("Fix 3", "stand-in", fixes.faststart)]
    monkeypatch.setitem(FIXES, Action.FASTSTART, steps)
    assert run(monkeypatch, path, "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert result["fix"] == "Fix 3"
    assert "Regrouping failed." in result["notes"]


def test_json_failure(monkeypatch, tmp_path, capsys):
    assert run(monkeypatch, tmp_path / "sample_a.mp4", "--json") == 1
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert captured.err == ""
    assert (result["error"], result["header"]) == ("File not found.", None)
    assert result["report"] is None  # nothing was read
    assert list(tmp_path.iterdir()) == []


def test_json_when_the_report_cannot_be_saved(monkeypatch, tmp_path, capsys):
    path = tmp_path / "sample_a.mp4"
    path.write_bytes(b"\0\0\0\x08moov\0\0\0\x08mdat")
    monkeypatch.setattr("tg_streamfix.detect.read_streams", lambda *args: [])
    monkeypatch.setattr("tg_streamfix.detect.read_tracks", lambda *args: [])

    def denied(report):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Report, "save", denied)
    assert run(monkeypatch, path, "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert result["header"]["at_start"]
    assert result["report"] is None
    assert result["notes"] == ["Could not save a report beside the video: Permission denied"]


def test_failure_when_the_report_cannot_be_saved(monkeypatch, tmp_path, capsys):
    def fail(path, args, report, result):
        report.add("read something")
        raise StreamfixError("broken")

    def denied(report):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(cli, "process", fail)
    monkeypatch.setattr(Report, "save", denied)
    assert run(monkeypatch, tmp_path / "sample_a.mp4") == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Could not save a report beside the video: Permission denied" in captured.err


def test_json_crash(monkeypatch, tmp_path, capsys):
    def crash(*unused):
        raise ZeroDivisionError("boom")

    monkeypatch.setattr("tg_streamfix.cli.process", crash)
    with pytest.raises(ZeroDivisionError):
        run(monkeypatch, tmp_path / "sample_a.mp4", "--json")
    assert json.loads(capsys.readouterr().out)["error"] == "ZeroDivisionError('boom')"


def test_json_without_access(monkeypatch, tmp_path, capsys):
    def denied(path):
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "is_dir", denied)  # as before Python 3.14
    assert run(monkeypatch, tmp_path / "sample_a.mp4", "--json") == 1
    assert json.loads(capsys.readouterr().out)["error"] == "denied"


def test_crash_does_not_stop_the_folder(monkeypatch, tmp_path, capsys):
    def crash(path, *unused):
        if path.name == "sample_a.mp4":
            raise ZeroDivisionError("boom")

    for name in ("sample_a.mp4", "sample_b.mp4"):
        (tmp_path / name).touch()
    monkeypatch.setattr(cli, "process", crash)
    assert run(monkeypatch, tmp_path) == 1
    captured = capsys.readouterr()
    assert "Done       1 already fine, 1 failed" in captured.out
    assert "ZeroDivisionError: boom" in captured.err
    assert run(monkeypatch, tmp_path, "--json") == 1
    results = [json.loads(text) for text in capsys.readouterr().out.splitlines()]
    assert [result["error"] for result in results] == ["ZeroDivisionError('boom')", None]


@needs_ffmpeg
def test_fix_1(monkeypatch, tmp_path, capsys):
    path = make_video(tmp_path)
    original = path.read_bytes()
    assert run(monkeypatch, path) == 0
    assert run(monkeypatch, path) == 0
    out = capsys.readouterr().out
    assert "Fix 1      move header to start... 0.0 MB, OK" in out
    fixed = [tmp_path / f"{path.stem}_streamfix.mp4", tmp_path / f"{path.stem}_streamfix_2.mp4"]
    assert all(f"Saved      {f.name}" in out for f in fixed)
    assert sorted(tmp_path.iterdir()) == sorted([path, *fixed])
    assert all(find_header(read_boxes(f)).at_start for f in fixed)
    assert path.read_bytes() == original


@needs_ffmpeg
@needs_mp4box
def test_fix_2(monkeypatch, tmp_path, capsys):
    path = make_video(tmp_path)
    original = path.read_bytes()
    limit = header_size(path)
    monkeypatch.setattr("tg_streamfix.detect.HEADER_LIMIT", limit)
    assert run(monkeypatch, path) == 0
    assert "Fix 2      regroup... 0.0 MB, OK" in capsys.readouterr().out
    fixed = tmp_path / f"{path.stem}_streamfix.mp4"
    assert header_size(fixed) < limit
    assert path.read_bytes() == original


def cut_off(path, keep=0.6):
    data = path.read_bytes()
    path.write_bytes(data[: int(len(data) * keep)])
    return data[: int(len(data) * keep)]


@needs_ffmpeg
@pytest.mark.parametrize("delay", ["0", "2"], ids=["from-zero", "starting-late"])
def test_recovers_a_cut_off_file(monkeypatch, tmp_path, capsys, delay):
    path = make_video(tmp_path, "-output_ts_offset", delay, "-movflags", "+faststart")
    original = cut_off(path)
    assert run(monkeypatch, path, "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["cause"], result["fix"], result["error"]) == ("incomplete_file", "Recover", None)
    assert 1 < result["seconds_missing"] < 4
    fixed = tmp_path / f"{path.stem}_streamfix.mp4"
    assert result["output"] == str(fixed)
    assert sorted(tmp_path.iterdir()) == sorted([path, fixed])
    assert path.read_bytes() == original
    copy = read_video(fixed, Report(path))
    assert (copy.cut_at, copy.header.at_start) == (None, True)
    assert any("incomplete" in note for note in result["notes"])


@needs_ffmpeg
@needs_mp4box
def test_recovered_file_gets_the_other_fixes(monkeypatch, tmp_path, capsys):
    path = make_video(tmp_path, "-movflags", "+faststart")
    cut_off(path)
    # Small enough for the recovered copy's header, but not for its regrouped one.
    assert run(monkeypatch, path) == 0
    recovered = tmp_path / f"{path.stem}_streamfix.mp4"
    limit = header_size(recovered)
    recovered.unlink()
    capsys.readouterr()
    monkeypatch.setattr("tg_streamfix.detect.HEADER_LIMIT", limit)
    assert run(monkeypatch, path) == 0
    out = capsys.readouterr().out
    assert "Recover    keep the complete part... 0.0 MB, OK\nFix 2      regroup... 0.0 MB, OK" in out
    assert f"Saved      {recovered.name}" in out
    assert header_size(recovered) < limit


@needs_ffmpeg
def test_check_reports_a_cut_off_file(monkeypatch, tmp_path, capsys):
    path = make_video(tmp_path, "-movflags", "+faststart")
    cut_off(path)
    assert run(monkeypatch, path, "--check") == 0
    out = capsys.readouterr().out
    assert "incomplete file: data ends at 0:0" in out
    assert "Result     The file is incomplete." in out
    assert list(tmp_path.iterdir()) == [path]


def test_time_before_a_late_start_is_not_recovered_data(tmp_path):
    late = Track("vide", 1000, [(100, 10)], [], 2, False, 1, 1, 100, 1, missing_from=2.05)
    video = Video(tmp_path / "sample_a.mp4", Header(8, True), [], [late])
    with pytest.raises(StreamfixError, match="almost no video data"):
        cli.fix_incomplete(video, None, False, Report(video.path), {})


@needs_ffmpeg
def test_cannot_recover_without_a_header(monkeypatch, tmp_path, capsys):
    path = make_video(tmp_path)  # header at the end, so it is what is lost
    cut_off(path)
    assert run(monkeypatch, path) == 1
    assert "incomplete" in capsys.readouterr().err
    assert list(tmp_path.glob("*.mp4")) == [path]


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
    assert "Check the audio sync" in out

    fixed = tmp_path / f"{path.stem}_streamfix.mp4"
    assert sorted(tmp_path.iterdir()) == sorted([path, fixed])
    before, after = (next(t for t in read_tracks(p, read_boxes(p)) if t.kind == "vide") for p in (path, fixed))
    assert len(before.timing) > 200
    assert after.timescale == 60000
    assert after.timing[0][1] == 1001
    assert len(after.timing) <= 2  # the last frame may differ
    assert after.seek_points == before.seek_points > 1
    assert path.read_bytes() == original


def make_h264_video(folder):
    """H.264 with B-frames, durations of 1500 and 1501 ticks, and a gap of a few milliseconds in the audio."""
    even, path = folder / "even.mp4", folder / NAME
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=60000/1001:duration=5"]
        + ["-f", "lavfi", "-i", "sine=sample_rate=48000:duration=5", "-c:v", "libx264", "-preset", "veryfast"]
        + ["-x264-params", "keyint=30:bframes=3:open-gop=1", "-c:a", "aac", str(even)],
        check=True,
    )
    subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(even), "-c", "copy", "-video_track_timescale", "90000"]
        + ["-bsf:v", r"setts=pts=PTS+mod(N\,2):dts=DTS+mod(N\,2)"]
        # everything from the 100th audio packet on is 134 samples later
        + ["-bsf:a", r"setts=pts=PTS+gte(N\,100)*134:dts=DTS+gte(N\,100)*134", str(path)],
        check=True,
    )
    even.unlink()
    return path


def remove_video_length(path):
    """Make the header give the video no length and time two samples too few, as seen in real files."""
    data = bytearray(path.read_bytes())
    mdhd, stts = data.find(b"mdhd"), data.find(b"stts")  # the video track comes first
    assert data[mdhd + 4] == 0  # 32-bit fields
    data[mdhd + 20 : mdhd + 24] = bytes(4)
    entries, short = int.from_bytes(data[stts + 8 : stts + 12]), 2
    size, before = int.from_bytes(data[stts - 4 : stts]), entries
    while short:
        last = stts + 12 + (entries - 1) * 8
        count = int.from_bytes(data[last : last + 4])
        taken = min(count, short)
        data[last : last + 4] = (count - taken).to_bytes(4)
        short -= taken
        entries -= count == taken
    data[stts + 8 : stts + 12] = entries.to_bytes(4)
    if removed := (before - entries) * 8:  # MP4Box rejects leftover bytes, so shrink every box around them
        assert data.find(b"moov") > data.find(b"mdat")  # or the chunk offsets would move too
        for kind in (b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stts"):
            at = data.find(kind) - 4  # the first of each is the video track's
            data[at : at + 4] = (int.from_bytes(data[at : at + 4]) - removed).to_bytes(4)
        del data[stts - 4 + size - removed : stts - 4 + size]
    path.write_bytes(data)


def move_header_to_start(path, target):
    """Move the header in front of the video data as it is."""
    data = path.read_bytes()
    boxes = {b.type: b for b in read_boxes(path)}
    moov, mdat = boxes["moov"], boxes["mdat"]
    header = bytearray(data[moov.offset : moov.offset + moov.size])
    at = header.find(b"stco")
    while at != -1:  # the video data moves back by the size of the header
        for i in range(int.from_bytes(header[at + 8 : at + 12])):
            entry = slice(at + 12 + i * 4, at + 16 + i * 4)
            header[entry] = (int.from_bytes(header[entry]) + moov.size).to_bytes(4)
        at = header.find(b"stco", at + 4)
    end = moov.offset + moov.size
    target.write_bytes(data[: mdat.offset] + header + data[mdat.offset : moov.offset] + data[end:])


def packet_hashes(path):
    command = ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v", "-map", "0:a", "-c", "copy"]
    command += ["-f", "streamhash", "-hash", "md5", "-"]
    out = subprocess.run(command, check=True, capture_output=True, text=True).stdout
    return [line for line in out.splitlines() if not line.startswith("#")]  # the header names the timescale


def read_track(path, kind):
    return next(t for t in read_tracks(path, read_boxes(path)) if t.kind == kind)


@needs_ffmpeg
@needs_mp4box
@pytest.mark.parametrize("length", [True, False], ids=["healthy", "no-video-length"])
def test_fix_3_on_h264(monkeypatch, tmp_path, tmp_path_factory, capsys, length):
    path = make_h264_video(tmp_path)
    regrouped = tmp_path_factory.mktemp("regrouped") / "out.mp4"
    interleave(path, regrouped, Report(path))
    monkeypatch.setattr("tg_streamfix.detect.HEADER_LIMIT", header_size(regrouped))
    if not length:
        remove_video_length(path)
    original = path.read_bytes()
    assert run(monkeypatch, path) == 0, capsys.readouterr().err
    out = capsys.readouterr().out
    assert ("regroup... 0.0 MB, still too big" if length else "regroup... failed\n           Regrouping failed") in out
    assert "Fix 3      retime... 0.0 MB, OK" in out

    fixed = tmp_path / f"{path.stem}_streamfix.mp4"
    before, after = read_track(path, "vide"), read_track(fixed, "vide")
    assert after.seek_points == before.seek_points > 1
    assert len(after.timing) < len(before.timing)
    for kind in ("vide", "soun"):
        times = read_track(path, kind).sample_times()
        assert read_track(fixed, kind).sample_times() == pytest.approx(times, abs=0.02)
    assert packet_hashes(fixed) == packet_hashes(path)
    assert path.read_bytes() == original


@needs_ffmpeg
def test_video_without_length(monkeypatch, tmp_path, capsys):
    path = make_h264_video(tmp_path)
    remove_video_length(path)
    assert run(monkeypatch, path, "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["cause"], result["fix"]) == ("no_video_length", "Fix 1")
    assert float(result["streams"][0]["duration"]) == pytest.approx(5, abs=0.1)
    assert result["notes"] == []


@needs_ffmpeg
def test_video_without_length_and_header_at_start(monkeypatch, tmp_path, tmp_path_factory, capsys):
    path = make_h264_video(tmp_path)
    remove_video_length(path)
    # FFmpeg would write the length again, so move the header without it.
    moved = tmp_path_factory.mktemp("moved") / NAME
    move_header_to_start(path, moved)
    assert find_header(read_boxes(moved)).at_start
    assert run(monkeypatch, moved, "--check") == 0
    out = capsys.readouterr().out
    assert "at start" in out
    assert "Result     The header gives no video length. Run again without --check" in out
    assert run(monkeypatch, moved) == 0
    out = capsys.readouterr().out
    assert "the header gives no video length\n" in out
    assert "Fix 1      move header to start... 0.0 MB, OK" in out
    assert "Header position" not in out
    assert not read_video(moved.with_name(f"{moved.stem}_streamfix.mp4"), Report(moved)).no_length


@needs_ffmpeg
def test_rejects_copy_without_video_length(tmp_path):
    path = make_h264_video(tmp_path)
    source = read_video(path, Report(path))
    copy = tmp_path / "out.mp4"
    fixes.faststart(source, copy, Report(path))
    data = bytearray(copy.read_bytes())
    at = data.find(b"mdhd")
    data[at + 20 : at + 24] = bytes(4)
    copy.write_bytes(data)
    with pytest.raises(StreamfixError, match="no length"):
        fixes.verify(source, copy, Report(path))


@needs_ffmpeg
def test_no_mp4box(monkeypatch, tmp_path, capsys):
    def find(tool):
        raise StreamfixError(MISSING[tool])

    path = make_video(tmp_path)
    monkeypatch.setattr(cli, "find", find)
    assert run(monkeypatch, path) == 0  # Fix 1 doesn't need it
    capsys.readouterr()
    monkeypatch.setattr("tg_streamfix.detect.HEADER_LIMIT", 100)
    assert run(monkeypatch, path) == 1
    captured = capsys.readouterr()
    assert "MP4Box not found" in captured.err
    assert "Fix 2" not in captured.out


@needs_ffmpeg
@needs_mp4box
@pytest.mark.parametrize(
    "encoder",
    [["libx264", "-x264-params", "bframes=3"], ["libx265", "-x265-params", "log-level=error:bframes=3"]],
    ids=["h264", "hevc"],
)
def test_retime_across_half_frame_gaps(tmp_path, encoder):
    path = tmp_path / "sample_a.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=128x72:rate=60:duration=8"]
        + ["-f", "lavfi", "-i", "sine=duration=8"]
        # frames of 1500 ticks, and every 100th one half a frame longer
        + ["-vf", r"settb=1/90000,setpts=N*1500+floor(N/100)*750", "-fps_mode", "passthrough"]
        + ["-enc_time_base:v", "1/90000", "-video_track_timescale", "90000", "-preset", "veryfast"]
        + ["-c:v", *encoder, "-c:a", "aac", str(path)],
        check=True,
    )
    source = read_video(path, Report(path))
    target = tmp_path / "out.mp4"
    fixes.retime(source, target, Report(path))
    fixes.verify_timing(source, fixes.verify(source, target, Report(path)), Report(path))
    times = read_track(target, "vide").sample_times()
    assert len(set(times)) == len(times) == 480


@needs_ffmpeg
@needs_mp4box
@pytest.mark.parametrize("rate", ["60000/1001", "49/2"])
def test_retime_with_a_start_between_ticks_of_the_copy(tmp_path, rate):
    path = tmp_path / "sample_a.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc=size=64x64:rate={rate}:duration=5"]
        + ["-f", "lavfi", "-i", "sine=duration=5", "-c:v", "libx264", "-preset", "veryfast", "-bf", "1"]
        + ["-video_track_timescale", "90000", "-c:a", "aac", str(path)],
        check=True,
    )
    target = tmp_path / "out.mp4"
    fixes.retime(read_video(path, Report(path)), target, Report(path))
    copy = read_track(target, "vide")
    assert len(copy.timing) <= 2  # the last frame may differ
    assert copy.sample_times() == pytest.approx(read_track(path, "vide").sample_times(), abs=0.001)


@needs_ffmpeg
@needs_mp4box
def test_retime_with_opus_and_ticks_longer_than_the_copys(monkeypatch, tmp_path):
    def regroup(step, target, report):
        assert not target.with_name("finer.mp4").exists()  # it would take disk space for nothing
        interleave(step, target, report)

    path = tmp_path / "sample_a.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=60000/1001:duration=5"]
        + ["-f", "lavfi", "-i", "sine=duration=5", "-c:v", "libx264", "-preset", "veryfast"]
        + ["-video_track_timescale", "16000", "-c:a", "libopus", str(path)],
        check=True,
    )
    source = read_video(path, Report(path))
    assert len(read_track(path, "vide").timing) > 10
    target = tmp_path / "out.mp4"
    monkeypatch.setattr(fixes, "interleave", regroup)
    fixes.retime(source, target, Report(path))
    copy = fixes.verify(source, target, Report(path))
    fixes.verify_seek_points(source, copy)
    fixes.verify_timing(source, copy, Report(path))
    assert len(read_track(target, "vide").timing) <= 2  # the last frame may differ
    assert read_track(target, "soun").sample_times() == read_track(path, "soun").sample_times()


def make_video_with_audio_times(folder, times):
    even, path = make_h264_video(folder), folder / "sample_a.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(even), "-c", "copy", "-bsf:a", f"setts=ts={times}", str(path)], check=True
    )
    return path


@needs_ffmpeg
@needs_mp4box
def test_retime_keeps_audio_that_would_drift(tmp_path):
    path = make_video_with_audio_times(tmp_path, "N*1000")  # 24 samples closer than the 1024 in a packet
    source = read_video(path, Report(path))
    target = tmp_path / "out.mp4"
    fixes.retime(source, target, Report(path))
    fixes.verify_timing(source, fixes.verify(source, target, Report(path)), Report(path))
    assert read_track(target, "soun").sample_times() == read_track(path, "soun").sample_times()


@needs_ffmpeg
@needs_mp4box
def test_retime_evens_out_a_big_audio_table(monkeypatch, tmp_path):
    path = make_video_with_audio_times(tmp_path, r"N*1024+mod(N\,2)")
    source = read_video(path, Report(path))
    monkeypatch.setattr(fixes, "AUDIO_TIMING_LIMIT", 100)
    assert len(read_track(path, "soun").timing) > 100
    target = tmp_path / "out.mp4"
    fixes.retime(source, target, Report(path))
    fixes.verify_timing(source, fixes.verify(source, target, Report(path)), Report(path))
    assert len(read_track(target, "soun").timing) <= 2  # the last packet may differ


@needs_ffmpeg
@needs_mp4box
def test_fix_1_goes_on_when_its_copy_is_too_big(monkeypatch, tmp_path, tmp_path_factory, capsys):
    path = make_video(tmp_path)
    moved = tmp_path_factory.mktemp("moved") / "out.mp4"
    regrouped = moved.with_name("regrouped.mp4")
    fixes.faststart(read_video(path, Report(path)), moved, Report(path))
    interleave(path, regrouped, Report(path))
    limit = header_size(moved)
    assert header_size(regrouped) < limit
    monkeypatch.setattr("tg_streamfix.detect.HEADER_LIMIT", limit)
    monkeypatch.setattr(cli, "decide", lambda *args: Action.FASTSTART)
    assert run(monkeypatch, path) == 0
    out = capsys.readouterr().out
    assert "Fix 1      move header to start... 0.0 MB, still too big\nFix 2      regroup... 0.0 MB, OK" in out
    assert "Header position" not in out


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
    assert sorted(tmp_path.iterdir()) == sorted([path, tmp_path / f"{path.stem}_report.txt"])


@pytest.mark.parametrize("options", [["--cpu"], ["--check", "--30fps"]])
def test_bad_options(monkeypatch, tmp_path, options):
    with pytest.raises(SystemExit) as stop:
        run(monkeypatch, tmp_path / "sample_a.mp4", *options)
    assert stop.value.code == 2


@needs_ffmpeg
@needs_mp4box
def test_still_too_big(monkeypatch, tmp_path, capsys):
    path = make_video(tmp_path)
    monkeypatch.setattr("tg_streamfix.detect.HEADER_LIMIT", 100)
    assert run(monkeypatch, path) == 1
    captured = capsys.readouterr()
    assert "still too big" in captured.out
    assert "Failed     Cannot rebuild safely: it needs exactly one video and one audio track." in captured.err
    saved = tmp_path / f"{path.stem}_report.txt"
    assert f"Report     {saved}" in captured.err
    assert sorted(tmp_path.iterdir()) == sorted([path, saved])
    report = saved.read_text("utf-8")
    assert "MP4Box" in report
    for private in (path.stem, str(tmp_path), tmp_path.as_posix(), "private title"):
        assert private not in report


@needs_ffmpeg
@needs_mp4box
@pytest.mark.parametrize("big", [False, True])
def test_suggests_splitting_a_big_video_that_stays_too_big(monkeypatch, tmp_path, capsys, big):
    path = make_uneven_video(tmp_path)
    if big:
        limits(monkeypatch, path, premium=True)
    monkeypatch.setattr("tg_streamfix.detect.HEADER_LIMIT", 100)
    assert run(monkeypatch, path) == 1
    error = capsys.readouterr().err
    assert "Could not fix without re-encoding." in error
    assert ("choose to split the video into parts" in error) is big


@needs_ffmpeg
def test_fix_fails(monkeypatch, tmp_path, capsys):
    def fail(source, target, report):
        target.write_bytes(b"partial")
        raise StreamfixError("Moving the header failed.")

    path = make_video(tmp_path)
    monkeypatch.setitem(FIXES, Action.FASTSTART, [("Fix 1", "move header to start", fail)])
    assert run(monkeypatch, path) == 1
    assert "move header to start... failed" in capsys.readouterr().out
    report = tmp_path / f"{path.stem}_report.txt"
    assert sorted(tmp_path.iterdir()) == sorted([path, report])
    assert "Failed: Moving the header failed." in report.read_text("utf-8")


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


@needs_ffmpeg
def test_folder(monkeypatch, tmp_path, capsys):
    video = make_video(tmp_path).rename(tmp_path / "sample_b.mp4")
    shutil.copy(video, tmp_path / "sample_b_streamfix.mp4")
    shutil.copy(video, tmp_path / "sample_b_30fps_2.mp4")
    (tmp_path / "sample_a.mp4").write_bytes(b"broken")
    (tmp_path / "notes.txt").touch()
    (tmp_path / "more.mp4").mkdir()
    before = set(tmp_path.iterdir())
    assert run(monkeypatch, tmp_path) == 1
    out = capsys.readouterr().out
    assert "Video      sample_a.mp4 (1 of 2)" in out
    assert "Video      sample_b.mp4 (2 of 2)" in out
    assert out.endswith("Done       1 fixed, 1 failed\n")
    assert set(tmp_path.iterdir()) - before == {tmp_path / "sample_b_streamfix_2.mp4"}


@needs_ffmpeg
def test_folder_json_has_one_line_per_video(monkeypatch, tmp_path, capsys):
    video = make_video(tmp_path).rename(tmp_path / "sample_a.mp4")
    shutil.copy(video, tmp_path / "sample_b.mp4")
    assert run(monkeypatch, tmp_path, "--check", "--json") == 0
    results = [json.loads(text) for text in capsys.readouterr().out.splitlines()]
    assert [Path(r["video"]).name for r in results] == ["sample_a.mp4", "sample_b.mp4"]
    assert [r["cause"] for r in results] == ["header_at_end"] * 2


def test_folder_without_videos(monkeypatch, tmp_path, capsys):
    (tmp_path / "sample_a_fixed.mp4").touch()  # from version 0.1.0
    assert run(monkeypatch, tmp_path, "--json") == 1
    assert "No MP4 to fix in this folder." in json.loads(capsys.readouterr().out)["error"]


def test_folder_without_videos_is_not_counted_as_a_video(monkeypatch, tmp_path, capsys):
    assert run(monkeypatch, tmp_path) == 1
    captured = capsys.readouterr()
    assert "No MP4 to fix in this folder." in captured.err
    assert "Video" not in captured.out
    assert "Done" not in captured.out


def test_folder_reports_a_broken_link(monkeypatch, tmp_path, capsys):
    target = tmp_path / "target"
    target.mkdir()
    _winapi.CreateJunction(str(target), str(tmp_path / "sample_a.mp4"))  # unlike a symlink, needs no extra rights
    target.rmdir()
    assert run(monkeypatch, tmp_path, "--json") == 1
    result = json.loads(capsys.readouterr().out)
    assert Path(result["video"]).name == "sample_a.mp4"
    assert result["error"] == "File not found."


def test_unreadable_folder(monkeypatch, tmp_path, capsys):
    def denied(folder):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(Path, "iterdir", denied)
    assert run(monkeypatch, tmp_path, "--json") == 1
    assert "Access is denied" in json.loads(capsys.readouterr().out)["error"]


def limits(monkeypatch, path, premium=False):
    """Make `path` count as too big to upload, so that it splits in two."""
    size = path.stat().st_size
    for module in (cli, fixes):
        monkeypatch.setattr(module, "FREE_LIMIT", size * 9 // 10)
    monkeypatch.setattr(cli, "PREMIUM_LIMIT", size * 2 if premium else size * 9 // 10)
    monkeypatch.setattr(fixes, "PART_SIZE", size * 6 // 10)


def samples(path, kind):
    tracks = read_tracks(path, read_boxes(path))
    return [sum(count for count, _ in t.timing) for t in tracks if t.kind == kind]


@needs_ffmpeg
def test_splits_a_video_too_big_to_upload(monkeypatch, tmp_path, capsys):
    folder = tmp_path / "100% sample"  # "%" means something to the segment muxer
    folder.mkdir()
    path = make_video(folder)
    limits(monkeypatch, path)
    assert run(monkeypatch, path, "--json") == 0
    result = json.loads(capsys.readouterr().out)
    parts = [Path(part) for part in result["parts"]]
    assert [p.name for p in parts] == [f"{path.stem}_part{n}_streamfix.mp4" for n in (1, 2)]
    assert result["fix"] == "Split" and result["output"] is None
    for kind in ("vide", "soun"):
        assert [sum(n) for n in zip(*(samples(p, kind) for p in parts))] == samples(path, kind)
    assert all(find_header(read_boxes(p)).at_start for p in parts)
    assert sorted(folder.iterdir()) == sorted([path, *parts])


@needs_ffmpeg
def test_fills_the_first_part_and_leaves_the_rest_to_the_last(monkeypatch, tmp_path, capsys):
    path = make_video(tmp_path, "-g", "10")
    limits(monkeypatch, path)
    size = path.stat().st_size
    monkeypatch.setattr(fixes, "PART_SIZE", size * 7 // 10)
    assert run(monkeypatch, path, "--json") == 0
    first, rest = (Path(p).stat().st_size / size for p in json.loads(capsys.readouterr().out)["parts"])
    assert 0.6 < first < 0.75 and rest < 0.45


@needs_ffmpeg
def test_splits_a_file_that_is_too_big_only_through_padding(monkeypatch, tmp_path, capsys):
    path = make_video(tmp_path)
    size = path.stat().st_size
    with path.open("ab") as file:
        file.write(size.to_bytes(4, "big") + b"free" + bytes(size - 8))
    limits(monkeypatch, path)
    assert run(monkeypatch, path, "--json") == 0
    assert len(json.loads(capsys.readouterr().out)["parts"]) == 2


@needs_ffmpeg
def test_script_keeps_one_file_under_the_premium_limit(monkeypatch, tmp_path, capsys):
    path = make_video(tmp_path, "-movflags", "+faststart")
    limits(monkeypatch, path, premium=True)
    assert run(monkeypatch, path, "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert result["parts"] is None
    assert result["notes"] == ["Over 2 GB: uploading it as one file needs Telegram Premium."]


@pytest.mark.parametrize(("answers", "splits"), [(["1"], False), (["", "3", "2"], True)], ids=["keep", "split"])
def test_asks_in_a_terminal(monkeypatch, tmp_path, answers, splits):
    path = tmp_path / "sample_a.mp4"
    path.write_bytes(b"x" * 10)
    limits(monkeypatch, path, premium=True)
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: True)
    replies = iter(answers)
    monkeypatch.setattr("builtins.input", lambda prompt: next(replies))
    assert cli.wants_split(path, cli.parse([str(path)]), {"notes": []}) is splits


@needs_ffmpeg
def test_no_part_is_left_when_one_fails(monkeypatch, tmp_path, capsys):
    path = make_video(tmp_path)
    limits(monkeypatch, path)
    real, calls = cli.free_output_path, []

    def fail_second(*args):
        calls.append(args)
        if len(calls) == 2:
            raise OSError(28, "No space left on device")
        return real(*args)

    monkeypatch.setattr(cli, "free_output_path", fail_second)
    assert run(monkeypatch, path) == 1
    assert [p.name for p in tmp_path.glob("*.mp4")] == [path.name]


@needs_ffmpeg
def test_rejects_parts_that_miss_data(monkeypatch, tmp_path):
    path = make_video(tmp_path)
    limits(monkeypatch, path)
    report = Report(path)
    source = read_video(path, report)
    folder = tmp_path / "parts"
    folder.mkdir()
    parts = fixes.split(source, folder, report)
    with pytest.raises(StreamfixError, match="data is missing"):
        fixes.verify_split(source, parts[:1], report)
    cut = parts[1]._replace(tracks=[t._replace(missing_from=1.0) for t in parts[1].tracks])
    with pytest.raises(StreamfixError, match="cut off"):
        fixes.verify_split(source, [parts[0], cut], report)


@needs_ffmpeg
def test_locked_part_does_not_stop_the_removal_of_the_others(monkeypatch, tmp_path, capsys):
    path = make_video(tmp_path)
    limits(monkeypatch, path)
    monkeypatch.setattr(fixes, "PART_SIZE", path.stat().st_size * 4 // 10)
    real, names, opened = cli.free_output_path, [], []

    def fail_third(*args):
        if len(names) == 2:
            opened.append(names[0].open("rb"))  # Windows can't remove an open file
            raise OSError(28, "No space left on device")
        names.append(real(*args))
        return names[-1]

    monkeypatch.setattr(cli, "free_output_path", fail_third)
    try:
        assert run(monkeypatch, path, "--json") == 1
    finally:
        for file in opened:
            file.close()
    result = json.loads(capsys.readouterr().out)
    assert "No space left on device" in result["error"]
    assert result["notes"] == [f"Could not remove {names[0].name}. Delete it yourself: it is only one part."]
    assert sorted(tmp_path.glob("*.mp4")) == sorted([path, names[0]])


@needs_ffmpeg
def test_rejects_a_part_that_a_fix_made_too_big(monkeypatch, tmp_path, capsys):
    path = make_video(tmp_path)
    limits(monkeypatch, path)
    monkeypatch.setattr(cli, "FREE_LIMIT", 1)  # the parts still pass the check in fixes, before they are fixed
    assert run(monkeypatch, path) == 1
    assert "over 2 GB after its fix" in capsys.readouterr().err
    assert list(tmp_path.glob("*.mp4")) == [path]


@needs_ffmpeg
@needs_mp4box
def test_30fps_leaves_parts_that_are_already_30_fps(monkeypatch, tmp_path, capsys):
    # 30 fps, then 60 from 3.5 s on: later than the cut, so only the second part is over 30.
    rates = r"fps=60,select=gte(t\,3.5)+not(mod(n\,2))"
    path = make_video(tmp_path, "-vf", rates, "-fps_mode", "vfr")
    limits(monkeypatch, path)
    assert run(monkeypatch, path, "--30fps", "--cpu", "--json") == 0
    parts = json.loads(capsys.readouterr().out)["parts"]
    assert [Path(p).name for p in parts] == [f"{path.stem}_part1_streamfix.mp4", f"{path.stem}_part2_30fps.mp4"]


@needs_ffmpeg
def test_30fps_refuses_a_slow_video_before_splitting_it(monkeypatch, tmp_path, capsys):
    path = make_video(tmp_path)
    limits(monkeypatch, path)
    monkeypatch.setattr(cli, "split", lambda *args: pytest.fail("was split"))
    assert run(monkeypatch, path, "--30fps", "--cpu") == 1
    assert "already 30 fps or lower" in capsys.readouterr().err


@needs_ffmpeg
def test_splits_a_video_that_starts_after_its_audio(monkeypatch, tmp_path, capsys):
    source = make_video(tmp_path, "-q:v", "1")  # mostly video, so that the middle of the file has seek points
    path = tmp_path / "late.mp4"
    inputs = ["-itsoffset", "3", "-i", str(source), "-i", str(source)]
    args = ["ffmpeg", "-v", "error", *inputs, "-map", "0:v", "-map", "1:a:0", "-c", "copy", str(path)]
    subprocess.run(args, check=True)
    limits(monkeypatch, path)
    assert run(monkeypatch, path, "--json") == 0
    assert len(json.loads(capsys.readouterr().out)["parts"]) == 2


@needs_ffmpeg
@needs_mp4box
def test_splits_a_video_with_chapter_thumbnails(monkeypatch, tmp_path, capsys):
    source = make_video(tmp_path)
    path = tmp_path / "chapters.mp4"
    tool = shutil.which("MP4Box") or shutil.which("MP4Box", path=GPAC_FOLDER)
    # The second copy of the video track becomes the thumbnails of the first.
    args = [tool, "-quiet", "-add", str(source), "-add", f"{source}#video", "-ref", "1:chap:4", "-new", str(path)]
    subprocess.run(args, check=True)
    streams = read_video(path, Report(path)).streams
    assert [s["disposition"]["attached_pic"] for s in streams if s["codec_type"] == "video"] == [0, 1]
    limits(monkeypatch, path)
    assert run(monkeypatch, path, "--json") == 0
    parts = json.loads(capsys.readouterr().out)["parts"]
    assert sum(samples(Path(p), "vide")[0] for p in parts) == samples(path, "vide")[0]


@needs_ffmpeg
def test_splits_the_complete_part_of_a_cut_off_file(monkeypatch, tmp_path, capsys):
    path = make_video(tmp_path, "-movflags", "+faststart")
    cut_off(path, 0.9)
    limits(monkeypatch, path)
    # Between the size of the complete part and that of its two halves.
    monkeypatch.setattr(cli, "FREE_LIMIT", path.stat().st_size * 7 // 10)
    assert run(monkeypatch, path, "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert len(result["parts"]) == 2 and result["seconds_missing"] > 0


@needs_ffmpeg
def test_complete_part_under_the_limit_is_not_split(monkeypatch, tmp_path, capsys):
    path = make_video(tmp_path, "-movflags", "+faststart")
    cut_off(path)
    limits(monkeypatch, path)
    # Just under the file's size: its complete part fits, as the copy's header is smaller.
    monkeypatch.setattr(cli, "FREE_LIMIT", path.stat().st_size - 1)
    assert run(monkeypatch, path, "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert result["parts"] is None and result["output"]


@needs_ffmpeg
def test_splits_a_video_with_hidden_audio_before_its_start(monkeypatch, tmp_path, capsys):
    source = make_video(tmp_path, "-g", "60")
    path = tmp_path / "trimmed.mp4"
    # Starts at the seek point before 1.5 s, and the edit list hides what comes before.
    args = ["ffmpeg", "-v", "error", "-ss", "1.5", "-i", str(source), "-map", "0", "-c", "copy", str(path)]
    subprocess.run(args, check=True)
    limits(monkeypatch, path)
    assert run(monkeypatch, path, "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert len(result["parts"]) == 2
    assert sum(samples(Path(p), "soun")[0] for p in result["parts"]) < samples(path, "soun")[0]
