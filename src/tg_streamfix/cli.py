import argparse
import ctypes
import io
import json
import os
import re
import shutil
import signal
import sys
import time
import traceback
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import mkdtemp

from .detect import HEADER_LIMIT, Action, Video, decide, describe_streams, read_video
from .errors import StreamfixError
from .fixes import (
    count_other_tracks,
    faststart,
    free_output_path,
    reencode_cpu,
    reencode_gpu,
    regroup,
    retime,
    verify,
    verify_seek_gap,
    verify_seek_points,
    verify_timing,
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

PROMPT = "Drag a video here and press Enter. Close the window to quit.\n> "


def paint(text: str, color: int | None, file) -> str:
    return f"\033[{color}m{text}\033[0m" if color and file.isatty() else text


def line(label: str, text: str, color: int | None = None, file=None, end: str = "\n") -> None:
    file = file or sys.stdout
    print(paint(f"{label:<11}", GREY, file) + paint(text, color, file), file=file, end=end, flush=True)


def mb(size: int) -> str:
    return f"{size / 1024 / 1024:.1f} MB"


def save_report(report: Report, result: dict, file=None) -> None:
    path = report.save()
    result["report"] = str(path)
    line("Report", rf"%LOCALAPPDATA%\tg-streamfix\reports\{path.name}", file=file)


def note(result: dict, label: str, text: str) -> None:
    """A warning, printed and kept for --json."""
    result["notes"].append(text)
    line(label, text, YELLOW)


def process(path: Path, args: argparse.Namespace, report: Report, result: dict) -> None:
    """Diagnose and fix one video. Fills `result`, which --json prints."""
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

    action = decide(header, video.no_length)
    # A header too big still wins.
    result["cause"] = "no_video_length" if video.no_length and action is Action.FASTSTART else CAUSES.get(action)
    if args.fps30:
        apply = reencode_cpu if args.cpu else reencode_gpu
        fix(video, [("30 fps", "re-encode, this can take long", apply)], report, result)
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
        fix(video, FIXES[action], report, result)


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


def fix(video: Video, steps: list, report: Report, result: dict) -> None:
    for label, description, apply in steps:
        reencoded = apply in (reencode_gpu, reencode_cpu)
        if apply in (regroup, retime):
            find("MP4Box")  # a missing tool is not a failed fix: stop with how to install it
        line(label, f"{description}... ", end="")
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
                    saved = target.rename(free_output_path(video.path, "_30fps" if reencoded else "_fixed"))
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
        raise StreamfixError("Could not fix without re-encoding. You can try --30fps.")

    result.update(fix=label, output=str(saved), copy=copy.summary())
    line("Saved", saved.name, GREEN)
    if dropped := count_other_tracks(video.streams) - count_other_tracks(copy.streams):
        note(result, "Note", f"Data tracks left out, such as timecode: {dropped}")
    if apply is faststart and not video.no_length:
        note(result, "Note", "Header position may not be the cause. If the copy won't play either, it is something else.")
    if apply is retime:
        note(result, "Check", "Audio sync near the end of the copy.")


def handle(path: Path, args: argparse.Namespace, result: dict) -> int:
    report = Report(path)
    try:
        process(path, args, report, result)
    except (StreamfixError, OSError) as error:
        result["error"] = str(error)
        line("Failed", str(error), RED, file=sys.stderr)
        # An OSError's full text holds the path in an escaped form the report can't filter.
        report.add(f"Failed: {error.strerror if isinstance(error, OSError) else error}")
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


def split_paths(text: str) -> list[str]:
    """The videos named on a typed line.

    Explorer pastes a dropped path, in quotes if it has spaces, and several drops end up side by side.
    """
    # Neither a quote nor a second "X:\" can be part of a Windows path. A network path, "\\server\share", starts a new one
    # after a space or an extension: elsewhere two backslashes can be part of one path.
    parts = re.split(r'"|(?=[A-Za-z]:[\\/])|(?:(?<=\s)|(?<=\.\w{3})|(?<=\.\w{4}))(?=\\\\)', text)
    return [path for part in parts if (path := part.strip())]


def window(argv: list[str]) -> None:
    """Fix the videos dropped on the exe, then each one dragged into its window, until the window is closed."""
    options = [a for a in argv if a.startswith("-")]  # such as from a shortcut; they apply to every video
    videos = [a for a in argv if not a.startswith("-")]
    while True:
        for video in videos:
            line("Video", Path(video).name)
            try:
                run([video, *options])
            except KeyboardInterrupt:
                print()
                line("Cancelled", "Nothing was saved.", YELLOW)
            except SystemExit:
                pass  # bad options; argparse has said why
            except Exception:
                traceback.print_exc()
            print()
        try:
            videos = split_paths(input(PROMPT))
        except EOFError:
            return
        except KeyboardInterrupt:
            print()
            videos = []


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


def run(argv: list[str]) -> int:
    """Handle one video, named in `argv` along with the options."""
    parser = argparse.ArgumentParser(
        prog="tg-streamfix",
        description="Fix an MP4 that won't stream in Telegram Desktop. The original is never changed.",
    )
    parser.add_argument("video", type=Path, help="the MP4 file to fix")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="only find the cause, don't write a fixed copy")
    mode.add_argument("--30fps", dest="fps30", action="store_true", help="re-encode to 30 fps on an Nvidia GPU")
    parser.add_argument("--cpu", action="store_true", help="with --30fps: use the CPU instead (very slow)")
    parser.add_argument("--json", action="store_true", help="print the result as JSON")
    args = parser.parse_args(argv)
    if args.cpu and not args.fps30:
        parser.error("--cpu only works together with --30fps")

    video = args.video.absolute()
    keys = ("header", "streams", "tracks", "cause", "fix", "output", "copy", "report", "error")
    result: dict = dict.fromkeys(keys) | {"notes": []}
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
        print(json.dumps(result, indent=1))
