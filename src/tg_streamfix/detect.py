import json
import re
from enum import Enum
from fractions import Fraction
from pathlib import Path
from typing import NamedTuple

from .boxes import Box, read_boxes
from .errors import StreamfixError
from .report import Report
from .tools import run
from .tracks import Track, read_tracks

# Telegram Desktop gives up after reading 8 MiB without starting playback; 7 leaves a safety margin.
# TODO: raise to 7.5 once a real video with a header that big plays. Generated ones already do.
HEADER_LIMIT = 7 * 1024 * 1024
MAX_FRAME_AREA = 3840 * 2160  # Telegram Desktop's own limit

CODEC_NAMES = {"h264": "H.264", "opus": "Opus"}


class Action(Enum):
    NONE = "none"
    FASTSTART = "faststart"
    REGROUP = "regroup"


class Header(NamedTuple):
    size: int
    at_start: bool

    @property
    def too_big(self) -> bool:
        return self.size >= HEADER_LIMIT


class Video(NamedTuple):
    path: Path
    header: Header
    streams: list[dict]
    tracks: list[Track]
    no_length: bool = False  # the header gives a video track no length

    @property
    def cut_at(self) -> float | None:
        """Seconds where the data of a file that was cut off runs out."""
        return min((t.missing_from for t in self.tracks if t.missing_from is not None), default=None)

    @property
    def length(self) -> float:
        """Seconds of video and audio that the header describes."""
        return max((t.start + t.length() for t in self.tracks if t.kind in ("vide", "soun")), default=0)

    def summary(self) -> dict:
        header = {**self.header._asdict(), "limit": HEADER_LIMIT, "too_big": self.header.too_big}
        return {"header": header, "streams": self.streams, "tracks": [t.summary() for t in self.tracks]}


def read_video(path: Path, report: Report) -> Video:
    boxes = read_boxes(path)
    report.add(describe_boxes(boxes))
    header = find_header(boxes)
    streams = read_streams(path, report)
    tracks = read_tracks(path, boxes)
    report.add("\n".join(json.dumps(t.summary()) for t in tracks))
    no_length = fill_durations(streams, tracks)
    video = Video(path, header, streams, tracks, no_length)
    # Cut off, and the header can't say where: nothing to recover from, as with fragments.
    end = path.stat().st_size
    if boxes[-1].offset + boxes[-1].size > end and (video.cut_at is None or any(b.type == "moof" for b in boxes)):
        raise StreamfixError(f"Not a valid MP4, or the file is incomplete (bad data at byte {boxes[-1].offset}).")
    return video


def fill_durations(streams: list[dict], tracks: list[Track]) -> bool:
    """Some headers give a video no length, and ffprobe then reports 0. The track's timing table still has it.

    Returns whether a video track had none.
    """
    lengths = {t.id: t.length() for t in tracks}
    no_length = False
    for stream in streams:
        number = int(stream.get("id", "0"), 16)  # cover art is a stream without a track
        if not float(stream.get("duration", 0)) and number in lengths:
            stream["duration"] = str(lengths[number])
            no_length = no_length or stream["codec_type"] == "video"
    return no_length


def find_header(boxes: list[Box]) -> Header:
    moov = next((b for b in boxes if b.type == "moov"), None)
    mdat = next((b for b in boxes if b.type == "mdat"), None)
    if moov is None or mdat is None:
        raise StreamfixError("Not a valid MP4, or the file is incomplete (header or video data missing).")
    return Header(moov.size, moov.offset < mdat.offset)


def decide(header: Header, no_length: bool) -> Action:
    if header.too_big:
        return Action.REGROUP
    # Telegram Desktop drops a stream without a length. Fix 1 writes the header again, with the length.
    return Action.NONE if header.at_start and not no_length else Action.FASTSTART


def describe_boxes(boxes: list[Box]) -> str:
    """List the boxes for the report. Fragmented files can have thousands, so the list is cut."""
    lines = [f"{b.type} offset={b.offset} size={b.size}" for b in boxes[:50]]
    fragments = sum(b.type == "moof" for b in boxes)
    return "\n".join([f"Boxes: {len(boxes)}, fragments (moof): {fragments}", *lines])


def read_streams(path: Path, report: Report) -> list[dict]:
    args = ["-v", "error", "-show_streams", "-of", "json", "-i", str(path)]
    streams = json.loads(run("Reading streams", "ffprobe", args, report))["streams"]
    for stream in streams:
        stream.pop("tags", None)  # may hold private metadata, and nothing here needs it
        if stream.get("width", 0) * stream.get("height", 0) > MAX_FRAME_AREA:
            report.add("Frame area is over 3840 x 2160")
    report.add(json.dumps(streams, indent=1))
    if not any(s["codec_type"] in ("video", "audio") for s in streams):
        raise StreamfixError("Not a valid MP4, or the file is incomplete (no video or audio found).")
    return streams


def describe_streams(streams: list[dict]) -> str:
    parts = []
    for stream in streams:
        if stream["codec_type"] not in ("video", "audio"):
            continue
        if stream["disposition"]["attached_pic"]:  # cover art, not a real video track
            continue
        codec = stream.get("codec_name", "unknown")
        name = CODEC_NAMES.get(codec, codec.upper())
        if re.search(r"10(le|be)$", stream.get("pix_fmt", "")):
            name += " 10-bit"
        parts.append(name)
        if stream["codec_type"] == "video" and stream["avg_frame_rate"] != "0/0":
            fps = float(Fraction(stream["avg_frame_rate"]))
            parts.append(f"{round(fps, 2):g} fps")
    return ", ".join(parts)
