import argparse
import io
import json
import os
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from .detect import HEADER_LIMIT, Action, Video, decide, describe_streams, read_video
from .errors import StreamfixError
from .fixes import count_other_tracks, faststart, free_output_path, regroup, retime, verify, verify_timing
from .report import Report

# Tried in order until the header is small enough.
FIXES = {
    Action.FASTSTART: [("Fix 1", "move header to start", faststart)],
    Action.REGROUP: [("Fix 2", "regroup", regroup), ("Fix 3", "retime", retime)],
}

CAUSES = {Action.FASTSTART: "header_at_end", Action.REGROUP: "header_too_big"}

GREY, GREEN, YELLOW, RED = 90, 92, 93, 91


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
    """A warning after a fix, printed and kept for --json."""
    result["notes"].append(text)
    line(label, text, YELLOW)


def process(path: Path, check: bool, report: Report, result: dict) -> None:
    """Diagnose and fix one video. Fills `result`, which --json prints."""
    if not path.is_file():
        raise StreamfixError("File not found.")
    if path.suffix.lower() != ".mp4":
        raise StreamfixError("Unsupported file type. Only MP4 is handled for now.")
    video = read_video(path, report)
    header = video.header
    result.update(video.summary())

    position = "at start" if header.at_start else "at end"
    line("Checking", f"header {mb(header.size)}, {position} (limit {HEADER_LIMIT // 1024 // 1024} MB)")
    line("", describe_streams(video.streams))

    action = decide(header)
    result["cause"] = CAUSES.get(action)
    if action is Action.NONE:
        print()
        line("Result", "No known issue found. If it still won't play, run the debug skill on the report.", GREEN)
        report.add("No known issue found.")
        save_report(report, result)
    elif check:
        print()
        problem = "is too big" if header.too_big else "is at the end"
        line("Result", f"The header {problem}. Run again without --check to fix it.", YELLOW)
    else:
        fix(video, action, report, result)


def fix(video: Video, action: Action, report: Report, result: dict) -> None:
    for label, description, apply in FIXES[action]:
        line(label, f"{description}... ", end="")
        try:
            # Beside the original, so the final move stays on one drive.
            with TemporaryDirectory(dir=video.path.parent, prefix="tg-streamfix-") as folder:
                target = Path(folder, "out.mp4")
                apply(video, target, report)
                copy = verify(video, target, report)
                if apply is retime:
                    verify_timing(video, copy, report)
                if not copy.header.too_big:
                    saved = target.rename(free_output_path(video.path))
        except (StreamfixError, OSError):
            print("failed\n")
            raise
        if not copy.header.too_big:
            print(f"{mb(copy.header.size)}, OK\n")
            break
        print(f"{mb(copy.header.size)}, still too big")
    else:
        print()
        raise StreamfixError("Could not fix without re-encoding.")

    result.update(fix=label, output=str(saved), copy=copy.summary())
    line("Saved", saved.name, GREEN)
    if dropped := count_other_tracks(video.streams) - count_other_tracks(copy.streams):
        note(result, "Note", f"Data tracks left out, such as timecode: {dropped}")
    if apply is faststart:
        note(result, "Note", "Header position may not be the cause. If the copy won't play either, it is something else.")
    if apply is retime:
        note(result, "Check", "Audio sync near the end of the copy.")


def handle(path: Path, check: bool, result: dict) -> int:
    report = Report(path)
    try:
        process(path, check, report, result)
    except (StreamfixError, OSError) as error:
        result["error"] = str(error)
        line("Failed", str(error), RED, file=sys.stderr)
        # An OSError's full text holds the path in an escaped form the report can't filter.
        report.add(f"Failed: {error.strerror if isinstance(error, OSError) else error}")
        save_report(report, result, file=sys.stderr)
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="tg-streamfix",
        description="Fix an MP4 that won't stream in Telegram Desktop. The original is never changed.",
    )
    parser.add_argument("video", type=Path, help="the MP4 file to fix")
    parser.add_argument("--check", action="store_true", help="only find the cause, don't write a fixed copy")
    parser.add_argument("--json", action="store_true", help="print the result as JSON")
    args = parser.parse_args()

    if os.name == "nt" and sys.stdout.isatty():
        os.system("")  # turns on colour support in the older Windows console
    # File names may not fit the output's encoding. Line buffering keeps stdout and stderr in order.
    sys.stdout.reconfigure(errors="replace", line_buffering=True)  # type: ignore[union-attr]
    sys.stderr.reconfigure(errors="replace")  # type: ignore[union-attr]

    video = args.video.absolute()
    keys = ("header", "streams", "tracks", "cause", "fix", "output", "copy", "report", "error")
    result: dict = dict.fromkeys(keys) | {"notes": []}
    if not args.json:
        return handle(video, args.check, result)
    try:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return handle(video, args.check, result)
    except Exception as error:
        result["error"] = repr(error)
        raise
    finally:
        # An unexpected exception still leaves one JSON object on stdout.
        print(json.dumps(result, indent=1))
