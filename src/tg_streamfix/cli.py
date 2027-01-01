import argparse
import ctypes
import io
import json
import os
import shutil
import signal
import sys
import time
import traceback
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import mkdtemp

from . import tools
from .detect import HEADER_LIMIT, Action, Video, decide, describe_streams, read_video
from .errors import StreamfixError
from .fixes import (
    ALREADY_30FPS,
    FREE_LIMIT,
    PREMIUM_LIMIT,
    above_30fps,
    count_other_tracks,
    expand,
    faststart,
    free_output_path,
    recover,
    reencode_cpu,
    reencode_gpu,
    regroup,
    retime,
    split,
    verify,
    verify_recovery,
    verify_seek_gap,
    verify_seek_points,
    verify_timing,
    videos_in,
)
from .report import Report
from .tools import find, status

# Tried in order until the header is small enough.
REGROUPING = [("Fix 2", "regroup", regroup), ("Fix 3", "retime", retime)]
# Moving the header can make it bigger, so Fix 1 goes on to the others when its copy is too big.
FIXES = {
    Action.FASTSTART: [("Fix 1", "move header to start", faststart), *REGROUPING],
    Action.REGROUP: REGROUPING,
}

CAUSES = {Action.FASTSTART: "header_at_end", Action.REGROUP: "header_too_big"}

GREY, GREEN, YELLOW, RED = 90, 92, 93, 91

SPLIT_QUESTION = [
    "This video is over 2 GB.",
    "1  keep one file (Telegram Premium, up to 4 GB)",
    "2  split into parts under 2 GB",
]


def paint(text: str, color: int | None, file) -> str:
    return f"\033[{color}m{text}\033[0m" if color and file.isatty() else text


def line(label: str, text: str, color: int | None = None, file=None, end: str = "\n") -> None:
    file = file or sys.stdout
    print(paint(f"{label:<11}", GREY, file) + paint(text, color, file), file=file, end=end, flush=True)


def mb(size: int) -> str:
    return f"{size / 1024 / 1024:.1f} MB"


def clock(seconds: float) -> str:
    minutes, seconds = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"


def save_report(report: Report, result: dict, file=None) -> None:
    try:
        path = report.save()
    except OSError as error:  # such as a folder without write access; the result still counts
        note(result, "Note", f"Could not save a report beside the video: {error.strerror}", file=file)
        return
    result["report"] = str(path)
    line("Report", str(path), file=file)


def note(result: dict, label: str, text: str, file=None) -> None:
    """A warning, printed and kept for --json."""
    result["notes"].append(text)
    line(label, text, YELLOW, file=file)


def wants_split(video: Path, args: argparse.Namespace, result: dict) -> bool:
    """Whether to cut a video over the free upload limit into parts. Asked before any work starts."""
    size = video.stat().st_size
    if size <= FREE_LIMIT:
        return False
    if size > PREMIUM_LIMIT:
        line("", "over 4 GB: too big to upload as one file, so it gets split", YELLOW)
        return True
    if tools.screen:
        return tools.screen.ask(SPLIT_QUESTION) == "2"
    if args.json or not (sys.stdin and sys.stdin.isatty() and sys.stdout.isatty()):
        note(result, "Note", "Over 2 GB: uploading it as one file needs Telegram Premium.")
        return False
    print()
    for text in SPLIT_QUESTION:
        line("", text)
    while True:
        try:
            choice = input("Choose 1 or 2: ").strip()
        except EOFError:
            raise StreamfixError("No choice made.") from None
        if choice in ("1", "2"):
            return choice == "2"


def process(path: Path, args: argparse.Namespace, report: Report, result: dict) -> None:
    """Diagnose and fix one video. Fills `result`, which --json prints."""
    if path.is_dir():
        videos_in(path)  # says why if the folder can't be read
        raise StreamfixError("No MP4 to fix in this folder. Subfolders and copies made by this tool are skipped.")
    if not path.is_file():
        raise StreamfixError("File not found.")
    if path.suffix.lower() != ".mp4":
        raise StreamfixError("Unsupported file type. Only MP4 is handled for now.")
    with status() as show:
        show("Checking   reading the video...")
        video = read_video(path, report)
    header = video.header
    result.update(video.summary())

    position = "at start" if header.at_start else "at end"
    line("Checking", f"header {mb(header.size)}, {position} (limit {HEADER_LIMIT // 1024 // 1024} MB)")
    line("", describe_streams(video.streams))

    if video.no_length:
        line("", "the header gives no video length")
    cut_at = video.cut_at
    if cut_at is not None:
        line("", f"incomplete file: data ends at {clock(cut_at)} of {clock(video.length)}", YELLOW)
        result["seconds_missing"] = round(video.length - cut_at, 3)

    splitting = not args.check and wants_split(path, args, result)

    action = decide(header, video.no_length)
    # A header too big still wins.
    result["cause"] = "no_video_length" if video.no_length and action is Action.FASTSTART else CAUSES.get(action)
    if cut_at is not None:
        result["cause"] = "incomplete_file"
    reencode = None
    if args.fps30:
        reencode = [("30 fps", "re-encode, this can take long", reencode_cpu if args.cpu else reencode_gpu)]

    if cut_at is not None and args.check:
        print()
        line("Result", "The file is incomplete. Run again without --check to keep the complete part.", YELLOW)
    elif cut_at is not None:
        fix_incomplete(video, reencode, splitting, report, result)
    elif splitting:
        fix_split(video, video, reencode, report, result)
    elif reencode:
        fix(video, video, reencode, report, result)
    elif action is Action.NONE:
        print()
        line("Result", "No known issue found. If it still won't play, run the debug skill on the report.", GREEN)
        report.add("No known issue found.")
        save_report(report, result)
    elif args.check:
        print()
        problem = "is too big" if header.too_big else "gives no video length" if video.no_length else "is at the end"
        line("Result", f"The header {problem}. Run again without --check to fix it.", YELLOW)
    else:
        fix(video, video, FIXES[action], report, result)


@contextmanager
def temporary_folder(parent: Path, result: dict):
    folder = Path(mkdtemp(dir=parent, prefix="tg-streamfix-"))
    try:
        yield folder
    finally:
        # A second Ctrl+C must not stop the cleanup.
        handler = signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            # Windows can keep the files of a tool stopped with Ctrl+C locked for a moment.
            for _ in range(50):
                try:
                    shutil.rmtree(folder)
                    break
                except PermissionError:
                    time.sleep(0.1)
            else:
                # Raising would hide a Ctrl+C, or report a copy that was saved as failed.
                print()
                note(result, "Note", f"Could not remove the temporary folder {folder.name}. Delete it yourself.")
        finally:
            signal.signal(signal.SIGINT, handler)


def fix_incomplete(video: Video, reencode: list | None, splitting: bool, report: Report, result: dict) -> None:
    """Keep the complete part of a cut-off video, then fix that as needed."""
    assert video.cut_at is not None
    # A track can start late, so the time before the first one is not data that was kept.
    first = max(0, min(t.start for t in video.tracks if t.kind in ("vide", "soun")))
    if video.cut_at - first < 1:
        raise StreamfixError("Not a valid MP4, or the file is incomplete (almost no video data).")
    line("Recover", "keep the complete part... ", end="")
    if tools.screen:
        tools.screen.step("Recover: complete part")
    with temporary_folder(video.path.parent, result) as folder:
        target = folder / "cut.mp4"
        try:
            recover(video, target, report)
            with status() as show:
                show("checking the copy...")
                cut = read_video(target, report)
                verify_recovery(video, cut)
        except (StreamfixError, OSError):
            print("failed\n")
            raise
        print(f"{mb(cut.header.size)}, OK")
        action = decide(cut.header, cut.no_length)
        if splitting and cut.path.stat().st_size > FREE_LIMIT:
            print()
            fix_split(video, cut, reencode, report, result)
        elif reencode or action is not Action.NONE:
            fix(video, cut, reencode or FIXES[action], report, result)
        else:
            print()
            saved = target.rename(free_output_path(video.path, "_streamfix"))
            finish("Recover", saved, video, cut, result)
    missing = clock(video.length - video.cut_at)
    note(result, "Note", f"The file is incomplete: the last {missing} is missing. A download may be cut off: try again.")


def finish(label: str, saved: Path, original: Video, copy: Video, result: dict) -> None:
    result.update(fix=label, output=str(saved), copy=copy.summary())
    line("Saved", saved.name, GREEN)
    if dropped := count_other_tracks(original.streams) - count_other_tracks(copy.streams):
        note(result, "Note", f"Data tracks left out, such as timecode: {dropped}")


def fix_split(original: Video, video: Video, reencode: list | None, report: Report, result: dict) -> None:
    """Cut `video` into parts and fix each. `video` is `original`, or the complete part of it."""
    if reencode and not above_30fps(video):
        raise StreamfixError(ALREADY_30FPS)
    line("Split", "into parts under 2 GB... ", end="")
    if tools.screen:
        tools.screen.step("Split: into parts")
    saved: list[Path] = []
    retimed = False
    with temporary_folder(original.path.parent, result) as folder:
        try:
            parts = split(video, folder, report)
        except (StreamfixError, OSError):
            print("failed\n")
            raise
        print(f"{len(parts)} parts, OK\n")
        try:
            for number, part in enumerate(parts, 1):
                name = original.path.with_name(f"{original.path.stem}_part{number}.mp4")
                steps = FIXES.get(decide(part.header, part.no_length))
                if reencode and above_30fps(part):  # the frame rate can change along the video
                    steps = reencode
                if steps:
                    _, apply, path, _ = save_fixed(part, steps, name, report, result)
                    saved.append(path)
                    retimed = retimed or apply is retime
                else:
                    saved.append(part.path.rename(free_output_path(name, "_streamfix")))
                if saved[-1].stat().st_size > FREE_LIMIT:  # re-encoding only aims at a bitrate
                    raise StreamfixError(f"Part {number} is over 2 GB after its fix, so no part was kept.")
        except BaseException:
            # Some of the parts would pass for the whole video.
            for path in saved:
                try:
                    path.unlink(missing_ok=True)
                except OSError:  # such as one open in a player; raising would hide why the split failed
                    note(result, "Note", f"Could not remove {path.name}. Delete it yourself: it is only one part.")
            raise
    result.update(fix="Split", parts=[str(path) for path in saved])
    for path in saved:
        line("Saved", path.name, GREEN)
    if dropped := count_other_tracks(original.streams) - count_other_tracks(parts[0].streams):
        note(result, "Note", f"Data tracks left out, such as timecode: {dropped}")
    if retimed:
        note(result, "Note", "Check the audio sync near the end of each part.")


def fix(original: Video, video: Video, steps: list, report: Report, result: dict) -> None:
    """Apply `steps` to `video` until one works. The copy is named after `original`."""
    label, apply, saved, copy = save_fixed(video, steps, original.path, report, result)
    finish(label, saved, original, copy, result)
    if apply is faststart and not video.no_length:
        note(result, "Note", "Header position may not be the cause. If the copy won't play either, it is something else.")
    if apply is retime:
        note(result, "Note", "Check the audio sync near the end of the copy.")


def save_fixed(video: Video, steps: list, name: Path, report: Report, result: dict) -> tuple:
    """Try `steps` on `video` and save the first good copy after `name`. Return its label, fix, path and contents."""
    for label, description, apply in steps:
        reencoded = apply in (reencode_gpu, reencode_cpu)
        if apply in (regroup, retime):
            find("MP4Box")  # a missing tool is not a failed fix: stop with how to install it
        line(label, f"{description}... ", end="")
        if tools.screen:
            tools.screen.step(f"{label}: {description}")
        try:
            # Beside the original, so the final move stays on one drive.
            with temporary_folder(video.path.parent, result) as folder:
                target = folder / "out.mp4"
                apply(video, target, report)
                with status() as show:
                    show("checking the copy...")
                    copy = verify(video, target, report)
                    if reencoded:
                        verify_seek_gap(video, copy)
                    else:
                        verify_seek_points(video, copy)
                    if apply is retime:
                        verify_timing(video, copy, report)
                if not copy.header.too_big:
                    saved = target.rename(free_output_path(name, "_30fps" if reencoded else "_streamfix"))
        except (StreamfixError, OSError) as error:
            # MP4Box can't read a header that times too few samples. FFmpeg can, so Fix 3 still gets its turn.
            if apply is regroup and isinstance(error, StreamfixError):
                print("failed")
                note(result, "", str(error))
                report.add(f"{label} failed: {error}")
                continue
            print("failed\n")
            raise
        if not copy.header.too_big:
            print(f"{mb(copy.header.size)}, OK\n")
            break
        print(f"{mb(copy.header.size)}, still too big")
    else:
        print()
        if reencoded:
            raise StreamfixError("The header is still too big at 30 fps.")
        if video.path.stat().st_size > FREE_LIMIT:  # each part gets a smaller header
            advice = "Run again and choose to split the video into parts."
        else:
            advice = "You can try --30fps."
        raise StreamfixError(f"Could not fix without re-encoding. {advice}")
    return label, apply, saved, copy


def handle(path: Path, args: argparse.Namespace, result: dict) -> int:
    report = Report(path)
    try:
        process(path, args, report, result)
    except (StreamfixError, OSError) as error:
        result["error"] = str(error)
        line("Failed", str(error), RED, file=sys.stderr)
        # An OSError's full text holds the path in an escaped form the report can't filter.
        reason = error.strerror if isinstance(error, OSError) else error
        if report.parts:  # else nothing was read, as with a wrong path, and the message says it all
            report.add(f"Failed: {reason}")
            save_report(report, result, file=sys.stderr)
        return 1
    return 0


def own_window() -> bool:
    """Whether the console window closes when the exe ends, as after dropping a video on it."""
    # stdin is None when a script starts the exe with it closed.
    if not (getattr(sys, "frozen", False) and sys.stdin and sys.stdin.isatty() and sys.stdout.isatty()):
        return False
    kernel32 = ctypes.windll.kernel32
    # A CREATE_NO_WINDOW console passes isatty() but has no window, so nobody could press Enter.
    if not kernel32.GetConsoleWindow():
        return False
    processes = (ctypes.c_uint32 * 3)()
    # 2 = only the exe itself: a PyInstaller onefile exe is a bootloader plus the app. A terminal adds its shell.
    return kernel32.GetConsoleProcessList(processes, len(processes)) == 2


def window(argv: list[str]) -> None:
    """Fix the videos dropped on the exe, and those dragged into its window."""
    # Imported here: it needs Windows.
    from .window import Window

    options = [a for a in argv if a.startswith("-")]  # such as from a shortcut; they apply to every video
    videos = [a for a in argv if not a.startswith("-")]

    def handle_one(video: str, result: dict) -> None:
        args = parse([video, *options])
        handle(args.video.absolute(), args, result)

    Window(handle_one).run(videos)


def main() -> int:
    if os.name == "nt" and sys.stdout.isatty():
        os.system("")  # turns on colour support in the older Windows console
    # File names may not fit the output's encoding. Line buffering keeps stdout and stderr in order.
    sys.stdout.reconfigure(errors="replace", line_buffering=True)  # type: ignore[union-attr]
    sys.stderr.reconfigure(errors="replace")  # type: ignore[union-attr]
    if not own_window():
        return run(sys.argv[1:])
    window(sys.argv[1:])
    return 0


def parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="tg-streamfix",
        description="Fix an MP4 that won't stream in Telegram Desktop. The original is never changed.",
    )
    parser.add_argument("video", type=Path, help="the MP4 file to fix, or a folder of them")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="only find the cause, don't write a fixed copy")
    mode.add_argument("--30fps", dest="fps30", action="store_true", help="re-encode to 30 fps on an Nvidia GPU")
    parser.add_argument("--cpu", action="store_true", help="with --30fps: use the CPU instead (very slow)")
    parser.add_argument("--json", action="store_true", help="print the result as JSON, for a folder one line per video")
    args = parser.parse_args(argv)
    if args.cpu and not args.fps30:
        parser.error("--cpu only works together with --30fps")
    return args


def run(argv: list[str]) -> int:
    """Handle the video or folder named in `argv` along with the options."""
    args = parse(argv)
    path = args.video.absolute()
    # Not Path.is_dir(): before Python 3.14 it can raise, for example without access, and --json would print nothing.
    if not os.path.isdir(path):
        return run_one(path, args, empty_result(), indent=1)

    videos = expand(path)
    if videos == [path]:  # nothing to fix in it, or no access
        return run_one(path, args, {"video": str(path)} | empty_result(), indent=None)

    # Imported here: it needs Windows.
    from .window import Entry, State

    entries = []
    for number, video in enumerate(videos, 1):
        if not args.json:
            line("Video", f"{video.name} ({number} of {len(videos)})")
        entry = Entry(str(video), result={"video": str(video)} | empty_result())
        try:
            run_one(video, args, entry.result, indent=None)
        except Exception as error:  # the other videos still get their turn, as in the window
            traceback.print_exc()
            entry.result["error"] = repr(error)
        entry.close()
        entries.append(entry)
        if not args.json:
            print()
    states = [entry.state for entry in entries]
    if not args.json:
        line("Done", ", ".join(f"{states.count(state)} {state.value[2]}" for state in State if state in states))
    return int(State.FAILED in states)


def empty_result() -> dict:
    keys = ("header", "streams", "tracks", "cause", "fix", "output", "parts", "copy", "report", "error", "seconds_missing")
    return dict.fromkeys(keys) | {"notes": []}


def run_one(video: Path, args: argparse.Namespace, result: dict, indent: int | None) -> int:
    if not args.json:
        return handle(video, args, result)
    try:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return handle(video, args, result)
    except Exception as error:
        result["error"] = repr(error)
        raise
    finally:
        # An unexpected exception still leaves one JSON object on stdout.
        print(json.dumps(result, indent=indent))
