import re
import shutil
import subprocess

from .errors import StreamfixError
from .report import Report

GPAC_FOLDER = r"C:\Program Files\GPAC"  # its installer does not always add it to PATH

FFMPEG_MISSING = "FFmpeg not found. Run: winget install --id Gyan.FFmpeg, then close this window and try again in a new one."
MISSING = {
    "ffmpeg": FFMPEG_MISSING,
    "ffprobe": FFMPEG_MISSING,
    "MP4Box": "MP4Box not found. Install GPAC from https://gpac.io",
}


def find(tool: str) -> str:
    exe = shutil.which(tool) or shutil.which(tool, path=GPAC_FOLDER)
    if exe is None:
        raise StreamfixError(MISSING[tool])
    return exe


def run(step: str, tool: str, args: list[str], report: Report) -> str:
    """Run a video tool and return its output. `step` names the work in the error message."""
    result = subprocess.run(
        [find(tool), *args], stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace"
    )
    # stdout stays out of the report: ffprobe prints metadata tags there.
    messages = re.sub(r"\x1b\[[\d;]*m", "", result.stderr).strip()
    report.add(f"{subprocess.list2cmdline([tool, *args])}\nexit code {result.returncode}\n{messages}".rstrip())
    if result.returncode != 0:
        raise StreamfixError(f"{step} failed. Details are in the report.")
    return result.stdout
