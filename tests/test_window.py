import time
import tomllib
from pathlib import Path
from threading import Timer
from types import SimpleNamespace

import pytest

from tg_streamfix import cli, window
from tg_streamfix.window import State, Window, split_paths


@pytest.mark.parametrize(
    ("text", "paths"),
    [
        ("", []),
        ("   ", []),
        (r"C:\videos\sample_a.mp4", [r"C:\videos\sample_a.mp4"]),
        (r'"C:\my videos\sample a.mp4" ', [r"C:\my videos\sample a.mp4"]),
        (r'C:\sample_a.mp4"D:\my videos\b.mp4"C:/c.mp4', [r"C:\sample_a.mp4", r"D:\my videos\b.mp4", "C:/c.mp4"]),
        (r"C:\sample_a.MOVC:\b.mp4 C:\c.mp4", [r"C:\sample_a.MOV", r"C:\b.mp4", r"C:\c.mp4"]),
        ("sample_a.mp4", ["sample_a.mp4"]),
        (r'"\\server\share\my videos\sample a.mp4"', [r"\\server\share\my videos\sample a.mp4"]),
        (r"C:\videos\\sample_a.mp4", [r"C:\videos\\sample_a.mp4"]),
        (
            r'C:\sample_a.mp4\\server\share\b.mp4"\\server\my share\c.mp4" \\server\share\d.mp4',
            [r"C:\sample_a.mp4", r"\\server\share\b.mp4", r"\\server\my share\c.mp4", r"\\server\share\d.mp4"],
        ),
        (r'"\\server\share\a.ts""\\server\share\b.mp4"', [r"\\server\share\a.ts", r"\\server\share\b.mp4"]),
    ],
    ids=["empty", "spaces", "one", "quoted", "several", "no-separator", "no-drive", "network", "doubled", "mixed"]
    + ["short-extension"],
)
def test_split_paths(text, paths):
    assert split_paths(text) == paths


class Stopped(Exception):
    """Ends a window that would stay open."""


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(window, "CLOSE_AFTER", 0.3)
    monkeypatch.setattr(window, "TYPING_PAUSE", 0.02)
    monkeypatch.setattr(window, "read_console", lambda: iter([]))


def stays_open(monkeypatch, shown: Window) -> bool:
    end = time.monotonic() + 1

    def sleep(seconds):
        if time.monotonic() > end:
            raise Stopped

    monkeypatch.setattr("time.sleep", sleep)
    try:
        return shown.wait()
    except Stopped:
        return True


def text_of(shown: Window, width=119, height=30) -> str:
    return "\n".join("".join(text for text, _ in line) for line in shown.page(width, height))


def test_closes_after_the_last_video(capsys):
    seen = []
    Window(lambda video, result: seen.append(video)).run(["sample_a.mp4", "sample_b.mp4"])
    assert seen == ["sample_a.mp4", "sample_b.mp4"]
    assert "2 already fine" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("state", "hold", "typed", "open_"),
    [
        (State.FIXED, False, "", False),
        (State.FINE, False, "", False),
        (State.FAILED, False, "", True),
        (State.CANCELLED, False, "", True),
        (State.FIXED, True, "", True),
        (State.FIXED, False, "C:", True),
    ],
    ids=["fixed", "fine", "failed", "cancelled", "key-pressed", "typing"],
)
def test_when_the_window_stays_open(monkeypatch, state, hold, typed, open_):
    shown = Window(lambda video, result: None)
    shown.add(["sample_a.mp4"])
    shown.queue[0].state = state
    shown.queue[0].result.update(output="sample_a_streamfix.mp4", error="broken")
    shown.hold, shown.typed = hold, typed
    assert stays_open(monkeypatch, shown) is open_


@pytest.mark.parametrize("missing", [12.5, 0.0])
def test_stays_open_after_fixing_an_incomplete_file(monkeypatch, missing):
    shown = Window(lambda video, result: None)
    shown.add(["sample_a.mp4"])
    shown.queue[0].state = State.FIXED
    shown.queue[0].result.update(output="sample_a_streamfix.mp4", seconds_missing=missing)
    assert stays_open(monkeypatch, shown)


@pytest.mark.parametrize("state", [None, State.RUNNING, State.FIXED], ids=["empty", "running", "done"])
def test_says_that_only_the_first_of_several_is_taken(state):
    shown = Window(lambda video, result: None)
    if state:
        shown.add(["sample_a.mp4"])
        shown.queue[0].state = state
        shown.queue[0].result["output"] = "sample_a_streamfix.mp4"
    assert "only the first of several" in text_of(shown)


def test_shows_the_version():
    version = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    assert f"tg-streamfix · v{version}" in text_of(Window(lambda video, result: None))


def test_selecting_text_pauses_the_page_and_keeps_the_window_open(monkeypatch, capsys):
    shown = Window(lambda video, result: None)
    shown.add(["sample_a.mp4"])
    shown.queue[0].state = State.FINE
    monkeypatch.setattr(window, "selecting", lambda: True)
    assert stays_open(monkeypatch, shown)
    assert capsys.readouterr().out == ""
    monkeypatch.setattr(window, "selecting", lambda: False)
    assert stays_open(monkeypatch, shown)
    assert "sample_a.mp4" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("flags", "end", "selected", "ended"),
    [(0x0, 5, False, False), (0x7, 5, True, True), (0xF, 5, True, False), (0x7, 9, True, False), (0x1, 5, True, False)],
    ids=["nothing", "click", "button-down", "text", "keyboard"],
)
def test_only_a_plain_click_ends_its_selection(monkeypatch, flags, end, selected, ended):
    sent = []
    kernel32 = SimpleNamespace(
        GetConsoleSelectionInfo=lambda info: info.__setitem__(slice(4), (flags, 5, 5, end)), GetConsoleWindow=lambda: 1
    )
    user32 = SimpleNamespace(PostMessageW=lambda *args: sent.append(args))
    monkeypatch.setattr(window.ctypes, "windll", SimpleNamespace(kernel32=kernel32, user32=user32))
    assert window.selecting() is selected
    assert bool(sent) is ended


def test_empty_window_stays_open(monkeypatch):
    assert stays_open(monkeypatch, Window(lambda video, result: None))


def test_video_dropped_during_a_fix_joins_the_queue(monkeypatch, tmp_path):
    dropped = tmp_path / "sample b.mp4"
    dropped.touch()
    monkeypatch.setattr(window, "read_console", lambda: iter([f'"{dropped}"']))  # no Enter
    seen = []

    def handle(video, result):
        seen.append(video)
        end = time.monotonic() + 10
        while len(shown.queue) < 2 and time.monotonic() < end:
            time.sleep(0.01)

    shown = Window(handle)
    shown.run(["sample_a.mp4"])
    assert seen == ["sample_a.mp4", str(dropped)]


def test_typed_path_needs_enter(monkeypatch):
    def keys():
        yield "C:\\sample_x"
        time.sleep(0.2)
        assert shown.queue == []
        assert "> C:\\sample_x" in text_of(shown)
        yield "\ba.mp4\r"

    monkeypatch.setattr(window, "read_console", keys)
    seen = []
    shown = Window(lambda video, result: seen.append(video))
    shown.run([])
    assert seen == ["C:\\sample_a.mp4"]


def test_unfinished_path_is_checked_once(monkeypatch):
    checked = []

    def isfile(path):
        checked.append(path)
        return False

    monkeypatch.setattr("os.path.isfile", isfile)
    shown = Window(lambda video, result: None)
    shown.keys.put("C:\\sample_x")
    end = time.monotonic() + 0.3
    monkeypatch.setattr(shown, "draw", lambda: setattr(shown, "closed", time.monotonic() > end))
    shown.listen()
    assert checked == ["C:\\sample_x"]


def test_dropped_video_is_not_held_up_by_earlier_text(monkeypatch, tmp_path):
    dropped = tmp_path / "sample_a.mp4"
    dropped.touch()

    def keys():
        yield f'"{tmp_path}\\gone.mp4"'
        time.sleep(0.2)
        assert shown.queue == []
        yield f'"{dropped}"'  # no Enter

    monkeypatch.setattr(window, "read_console", keys)
    monkeypatch.setattr(window, "CLOSE_AFTER", 1)
    seen = []
    shown = Window(lambda video, result: seen.append(video))
    end = time.monotonic() + 5

    def sleep(seconds, sleep=time.sleep):
        if time.monotonic() > end:
            raise Stopped
        sleep(seconds)

    monkeypatch.setattr("time.sleep", sleep)
    shown.run([])
    assert seen == [str(tmp_path / "gone.mp4"), str(dropped)]


def test_dropped_folder_queues_its_videos(monkeypatch, tmp_path):
    for name in ("sample_b.mp4", "sample_a.MP4", "sample_a_streamfix.mp4", "notes.txt"):
        (tmp_path / name).touch()
    monkeypatch.setattr(window, "read_console", lambda: iter([f'"{tmp_path}"']))  # no Enter
    monkeypatch.setattr(window, "CLOSE_AFTER", 1)
    seen = []

    def handle(video, result):
        seen.append(Path(video).name)

    shown = Window(handle)
    end = time.monotonic() + 5

    def sleep(seconds, sleep=time.sleep):
        if len(seen) == 3 or time.monotonic() > end:
            raise Stopped
        sleep(seconds)

    monkeypatch.setattr("time.sleep", sleep)
    with pytest.raises(Stopped):
        shown.run(["sample_c.mp4"])
    assert seen == ["sample_c.mp4", "sample_a.MP4", "sample_b.mp4"]


def test_typed_folder_needs_enter(monkeypatch, tmp_path):
    (tmp_path / "sample_a.mp4").touch()

    def keys():
        yield from str(tmp_path)
        time.sleep(0.2)
        assert shown.queue == []
        yield "\r"

    monkeypatch.setattr(window, "read_console", keys)
    seen = []
    shown = Window(lambda video, result: seen.append(video))
    shown.run([])
    assert seen == [str(tmp_path / "sample_a.mp4")]


def test_folder_without_videos_stays_in_the_queue(tmp_path):
    shown = Window(lambda video, result: None)
    shown.add([str(tmp_path)])
    assert [entry.path for entry in shown.queue] == [str(tmp_path)]


def test_goes_on_after_failures(monkeypatch):
    def handle(video, result):
        if video == "sample_a.mp4":
            result["error"] = "File not found."
        elif video == "sample_b.mp4":
            raise RuntimeError("boom")
        elif video == "sample_c.mp4":
            raise KeyboardInterrupt
        elif video == "sample_d.mp4":
            cli.parse([video, "--cpu"])
        else:
            result["output"] = "sample_e_streamfix.mp4"
            raise Stopped  # after the copy was saved

    shown = Window(handle)
    wait = shown.wait
    monkeypatch.setattr(shown, "wait", lambda: any(e.state is State.WAITING for e in shown.queue) and wait())
    shown.run([f"sample_{x}.mp4" for x in "abcde"])
    text = text_of(shown)
    assert "failed: File not found." in text
    assert "RuntimeError('boom') in test_window.py" in text
    assert "cancelled, nothing was saved" in text
    assert "--cpu only works together with --30fps" in text
    assert "fixed, saved as sample_e_streamfix.mp4" in text
    assert "1 fixed   3 failed   1 cancelled" in text


def test_shows_progress_of_the_current_video():
    pages = []

    def handle(video, result):
        result["header"] = {"size": 11 * 1024 * 1024, "at_start": False}
        shown.step("Fix 2: regroup")
        shown.progress("", 50)
        pages.append(text_of(shown))
        shown.progress("checking the copy...", None)
        pages.append(text_of(shown))

    shown = Window(handle)
    shown.add(["sample_a.mp4", "sample_b.mp4"])
    shown.fix_next()
    assert "Fix 2: regroup" in pages[0] and "█" * 15 + "░" * 15 + "  50%" in pages[0]
    assert "header 11.0 MB, at end (limit 7 MB)" in pages[0]
    assert "0 of 2 done" in pages[0]
    assert "checking the copy..." in pages[1] and "%" not in pages[1]


@pytest.mark.parametrize(("width", "height"), [(119, 30), (79, 25), (39, 12), (10, 3)])
def test_page_fits_the_window(width, height):
    shown = Window(lambda video, result: None)
    shown.add([f"C:\\videos\\{i} 動画 é {'long ' * 20}.mp4" for i in range(40)])
    for entry in shown.queue[:20]:
        entry.state, entry.result["error"] = State.FAILED, "Something went wrong. " * 10
    shown.queue[20].state = State.RUNNING
    shown.step("30 fps: re-encode, this can take long")
    shown.progress("", 100)
    lines = text_of(shown, width, height).split("\n")
    assert len(lines) <= height
    assert all(sum(map(window.char_width, line)) <= width for line in lines)


@pytest.mark.parametrize("name", ["sample_" * 15, "動画" * 30], ids=["narrow", "wide"])
def test_long_names_show_in_full_and_follow_the_window_size(name):
    shown = Window(lambda video, result: None)
    shown.add([f"{name}.mp4"] * 3)
    shown.queue[1].state = State.RUNNING
    shown.queue[2].result["output"] = f"{name}_streamfix.mp4"
    shown.queue[2].close()
    heights = []
    for width in (39, 79, 159, 199):
        lines = shown.rows(width, 99)
        assert "".join(line[1][0].strip() for line in lines) == f"{name}.mp4" * 3
        output = "".join(line[2][0] for line in lines if line[0][1] == window.GREEN and len(line) > 2)
        assert output.replace(" ", "") == f"fixed,savedas{name}_streamfix.mp4"
        fixed = [line for line in lines if line[0][1] == window.GREEN]
        assert all(sum(window.char_width(c) for text, _ in line for c in text) <= width for line in fixed)
        heights.append(len(lines))
    assert heights == sorted(heights, reverse=True) and heights[1] > heights[2]


def test_very_long_name_does_not_hide_the_current_video():
    shown = Window(lambda video, result: None)
    shown.add(["sample_" * 35 + ".mp4", "sample_b.mp4"])
    shown.queue[0].state = State.RUNNING
    shown.step("Fix 2: regroup")
    assert "Fix 2: regroup" in text_of(shown, 79, 18)


def test_very_long_name_does_not_hide_a_failed_video():
    shown = Window(lambda video, result: None)
    shown.add(["sample_" * 30 + ".mp4", "sample_b.mp4"])
    shown.queue[0].state, shown.queue[0].result["error"] = State.FAILED, "broken"
    shown.queue[1].state = State.FINE
    assert "failed: broken" in text_of(shown, 79, 20)


def test_long_queue_keeps_the_failed_and_the_current_video_in_view():
    shown = Window(lambda video, result: None)
    shown.add([f"sample_{i}.mp4" for i in range(40)])
    for entry in shown.queue[:30]:
        entry.state = State.FINE
    shown.queue[2].state, shown.queue[2].result["error"] = State.FAILED, "broken"
    shown.queue[30].state = State.RUNNING
    text = text_of(shown)
    assert "sample_2.mp4 " in text and "sample_30.mp4 " in text and "sample_31.mp4 " in text
    assert "more not shown" in text


def test_long_reason_is_shortened_when_the_queue_does_not_fit():
    shown = Window(lambda video, result: None)
    shown.add(["sample_a.mp4", "sample_b.mp4"])
    shown.queue[0].state = State.FAILED
    shown.queue[0].result.update(error="broken " * 90, report=r"C:\videos\sample_a_report.txt")
    shown.queue[1].state = State.RUNNING
    text = text_of(shown, 79, 25)
    assert "sample_a.mp4 " in text and "failed: broken" in text and "broken…" in text
    assert r"details in C:\videos\sample_a_report.txt" in text
    assert "sample_b.mp4 " in text and "more not shown" not in text


def test_shortened_reason_keeps_the_whole_report_path():
    shown = Window(lambda video, result: None)
    shown.add(["sample_a.mp4", "sample_b.mp4"])
    report = "C:\\" + "nested_folder\\" * 8 + "sample_a_report.txt"
    shown.queue[0].state = State.FAILED
    shown.queue[0].result.update(error="broken " * 90, report=report)
    shown.queue[1].state = State.RUNNING
    text = text_of(shown, 79, 25)
    assert "broken…" in text and "sample_b.mp4 " in text
    assert f"detailsin{report}" in "".join(text.split())


def test_copy_hint_fits_80_columns():
    shown = Window(lambda video, result: None)
    shown.add(["sample_a.mp4"])
    shown.queue[0].state = State.FINE
    assert "Select text and press Enter to copy." in text_of(shown, 79, 25)


def test_tall_result_does_not_hide_shorter_ones():
    shown = Window(lambda video, result: None)
    shown.add([f"sample_{i}.mp4" for i in range(20)])
    for entry in shown.queue[:5]:
        entry.state, entry.result["error"] = State.FAILED, "broken " * 90
    text = text_of(shown, height=31)
    assert "sample_4.mp4 " in text and "sample_0.mp4 " not in text
    assert "sample_5.mp4 " in text


@pytest.mark.parametrize("key", ["2", "22"], ids=["key", "held"])
def test_question_is_answered_with_a_key(key):
    answers, pages = [], []

    def handle(video, result):
        def press():
            pages.append(text_of(shown))
            shown.keys.put(key)

        Timer(0.2, press).start()
        answers.append(shown.ask(["This video is over 2 GB."]))

    shown = Window(handle)
    shown.run(["sample_a.mp4"])
    assert answers == ["2"]
    assert "This video is over 2 GB." in pages[0] and "Press 1 or 2." in pages[0]


def test_video_dropped_just_before_a_question_joins_the_queue(tmp_path):
    second = tmp_path / "sample_b.mp4"
    second.touch()
    handled = []

    def handle(video, result):
        handled.append(video)
        if len(handled) == 1:
            shown.typed = str(second)  # arrived, but not queued yet
            Timer(0.2, shown.keys.put, ["2"]).start()
            shown.ask(["This video is over 2 GB."])

    shown = Window(handle)
    shown.run(["sample_a.mp4"])
    assert handled == ["sample_a.mp4", str(second)]


def test_lists_the_parts_of_a_split_video():
    shown = Window(lambda video, result: None)
    shown.add(["sample_a.mp4"])
    entry = shown.queue[0]
    entry.result["parts"] = [r"C:\sample_a_part1_streamfix.mp4", r"C:\sample_a_part2_streamfix.mp4"]
    entry.close()
    assert entry.state is State.FIXED
    assert entry.outcome()[0][0] == "fixed, saved as sample_a_part1_streamfix.mp4, sample_a_part2_streamfix.mp4"
