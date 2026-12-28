import itertools
from pathlib import Path

from .boxes import read_boxes
from .detect import Header, find_header, read_streams
from .errors import StreamfixError
from .report import Report
from .tools import run

TRACK_TYPES = ("video", "audio", "subtitle")
MAX_DURATION_CHANGE = 0.1  # seconds


def faststart(source: Path, target: Path, report: Report) -> None:
    # Without -map, FFmpeg keeps only one track per type.
    maps = ["-map", "0:v?", "-map", "0:a?", "-map", "0:s?"]
    args = ["-v", "warning", "-i", str(source), *maps, "-c", "copy", "-movflags", "+faststart", str(target)]
    run("Moving the header", "ffmpeg", args, report)


def regroup(source: Path, target: Path, report: Report) -> None:
    args = ["-noprog", "-tmp", str(target.parent), "-inter", "1000", str(source), "-out", str(target)]
    run("Regrouping", "MP4Box", args, report)


def verify(source_streams: list[dict], target: Path, report: Report) -> tuple[Header, list[dict]]:
    """Check a fixed copy against the original's streams. The caller judges the header size."""
    header = find_header(read_boxes(target))
    report.add(f"Fixed copy: {header}")
    streams = read_streams(target, report)
    if not header.at_start:
        raise StreamfixError("The fixed copy was rejected: its header is not at the start.")
    for kind in TRACK_TYPES:
        before, after = durations(source_streams, kind), durations(streams, kind)
        if len(before) != len(after):
            raise StreamfixError(f"The fixed copy was rejected: it has {len(after)} of {len(before)} {kind} tracks.")
        if any(abs(a - b) > MAX_DURATION_CHANGE for a, b in zip(before, after)):
            raise StreamfixError(f"The fixed copy was rejected: the length of its {kind} changed.")
    return header, streams


def durations(streams: list[dict], kind: str) -> list[float]:
    return [float(s.get("duration", 0)) for s in streams if s["codec_type"] == kind]


def count_other_tracks(streams: list[dict]) -> int:
    return sum(s["codec_type"] not in TRACK_TYPES for s in streams)


def free_output_path(video: Path) -> Path:
    names = itertools.chain(["_fixed"], (f"_fixed_{i}" for i in itertools.count(2)))
    return next(p for name in names if not (p := video.with_name(f"{video.stem}{name}.mp4")).exists())
