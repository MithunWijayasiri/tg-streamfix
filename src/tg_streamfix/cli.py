import argparse
import sys
from pathlib import Path

from .boxes import read_boxes
from .detect import HEADER_LIMIT, Action, decide, describe_streams, find_header, read_streams
from .errors import StreamfixError

RESULTS = {
    Action.NONE: ("Result", "No known issue found."),
    Action.FASTSTART: ("Needs", "Fix 1, move header to start"),
    Action.REGROUP: ("Needs", "Fix 2, regroup (then Fix 3, rebuild, if still too big)"),
}


def line(label: str, text: str, file=None) -> None:
    print(f"{label:<11}{text}", file=file)


def mb(size: int) -> str:
    return f"{size / 1024 / 1024:.1f} MB"


def check(path: Path) -> None:
    if not path.is_file():
        raise StreamfixError("File not found.")
    if path.suffix.lower() != ".mp4":
        raise StreamfixError("Unsupported file type. Only MP4 is handled for now.")
    header = find_header(read_boxes(path))
    streams = read_streams(path)

    position = "at start" if header.at_start else "at end"
    line("Checking", f"header {mb(header.size)}, {position} (limit {HEADER_LIMIT // 1024 // 1024} MB)")
    line("", describe_streams(streams))
    line(*RESULTS[decide(header)])


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="tg-streamfix",
        description="Find out why an MP4 won't stream in Telegram Desktop.",
    )
    parser.add_argument("video", type=Path, help="the MP4 file to check")
    args = parser.parse_args()
    try:
        check(args.video)
    except (StreamfixError, OSError) as error:
        line("Failed", str(error), file=sys.stderr)
        return 1
    return 0
