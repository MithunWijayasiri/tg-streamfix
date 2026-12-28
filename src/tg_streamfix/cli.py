import argparse
import os
import sys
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

GREY, GREEN, YELLOW, RED = 90, 92, 93, 91


def paint(text: str, color: int | None, file) -> str:
    return f"\033[{color}m{text}\033[0m" if color and file.isatty() else text


def line(label: str, text: str, color: int | None = None, file=None, end: str = "\n") -> None:
    file = file or sys.stdout
    print(paint(f"{label:<11}", GREY, file) + paint(text, color, file), file=file, end=end, flush=True)


def mb(size: int) -> str:
    return f"{size / 1024 / 1024:.1f} MB"


def process(path: Path, report: Report) -> None:
    if not path.is_file():
        raise StreamfixError("File not found.")
    if path.suffix.lower() != ".mp4":
        raise StreamfixError("Unsupported file type. Only MP4 is handled for now.")
    video = read_video(path, report)
    header = video.header

    position = "at start" if header.at_start else "at end"
    line("Checking", f"header {mb(header.size)}, {position} (limit {HEADER_LIMIT // 1024 // 1024} MB)")
    line("", describe_streams(video.streams))

    action = decide(header)
    if action is Action.NONE:
        print()
        line("Result", "No known issue found.", GREEN)
        report.add("No known issue found.")
        line("Report", report.save())
    else:
        fix(video, action, report)


def fix(video: Video, action: Action, report: Report) -> None:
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

    line("Saved", saved.name, GREEN)
    if dropped := count_other_tracks(video.streams) - count_other_tracks(copy.streams):
        line("Note", f"Data tracks left out, such as timecode: {dropped}", YELLOW)
    if apply is faststart:
        line("Note", "Header position may not be the cause. If the copy won't play either, it is something else.", YELLOW)
    if apply is retime:
        line("Check", "Audio sync near the end of the copy.", YELLOW)


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="tg-streamfix",
        description="Fix an MP4 that won't stream in Telegram Desktop. The original is never changed.",
    )
    parser.add_argument("video", type=Path, help="the MP4 file to fix")
    args = parser.parse_args()

    if os.name == "nt" and sys.stdout.isatty():
        os.system("")  # turns on colour support in the older Windows console
    # File names may not fit the output's encoding. Line buffering keeps stdout and stderr in order.
    sys.stdout.reconfigure(errors="replace", line_buffering=True)  # type: ignore[union-attr]
    sys.stderr.reconfigure(errors="replace")  # type: ignore[union-attr]

    video = args.video.absolute()
    report = Report(video)
    try:
        process(video, report)
    except (StreamfixError, OSError) as error:
        line("Failed", str(error), RED, file=sys.stderr)
        # An OSError's full text holds the path in an escaped form the report can't filter.
        report.add(f"Failed: {error.strerror if isinstance(error, OSError) else error}")
        line("Report", report.save(), file=sys.stderr)
        return 1
    return 0
