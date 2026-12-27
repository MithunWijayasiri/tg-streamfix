import json
import re
import shutil
import subprocess
from enum import Enum
from fractions import Fraction
from pathlib import Path
from typing import NamedTuple

from .boxes import Box
from .errors import StreamfixError

# Telegram Desktop expects the header within about the first 8 MiB; 7 leaves a safety margin.
HEADER_LIMIT = 7 * 1024 * 1024

CODEC_NAMES = {"h264": "H.264", "opus": "Opus"}


class Action(Enum):
    NONE = "none"
    FASTSTART = "faststart"
    REGROUP = "regroup"


class Header(NamedTuple):
    size: int
    at_start: bool


def find_header(boxes: list[Box]) -> Header:
    moov = next((b for b in boxes if b.type == "moov"), None)
    mdat = next((b for b in boxes if b.type == "mdat"), None)
    if moov is None or mdat is None:
        raise StreamfixError("Not a valid MP4, or the file is incomplete (header or video data missing).")
    return Header(moov.size, moov.offset < mdat.offset)


def decide(header: Header) -> Action:
    if header.size >= HEADER_LIMIT:
        return Action.REGROUP
    return Action.NONE if header.at_start else Action.FASTSTART


def read_streams(path: Path) -> list[dict]:
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        raise StreamfixError("FFmpeg not found. Run: winget install --id Gyan.FFmpeg, then reopen the terminal.")
    result = subprocess.run(
        [ffprobe, "-v", "error", "-show_streams", "-of", "json", "-i", str(path.resolve())],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        raise StreamfixError(f"Reading streams failed: {result.stderr.strip()}")
    streams = json.loads(result.stdout)["streams"]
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
