import re
import shutil
import subprocess
import sys
from contextlib import contextmanager
from threading import Thread

from .errors import StreamfixError
from .report import Report

GPAC_FOLDER = r"C:\Program Files\GPAC"  # its installer does not always add it to PATH

FFMPEG_MISSING = "FFmpeg not found. Run: winget install --id Gyan.FFmpeg, then close this window and try again in a new one."
MISSING = {
    "ffmpeg": FFMPEG_MISSING,
    "ffprobe": FFMPEG_MISSING,
    "MP4Box": "MP4Box not found. Install GPAC from https://gpac.io",
}


class Screen:
    """Shows the work in its own way instead of on the current line."""

    def step(self, text: str) -> None:
        raise NotImplementedError

    def progress(self, text: str, percent: int | None) -> None:
        raise NotImplementedError

    def ask(self, question: list[str]) -> str:
        """Wait for the user to choose "1" or "2"."""
        raise NotImplementedError


screen: Screen | None = None  # set by the exe window


def find(tool: str) -> str:
    exe = shutil.which(tool) or shutil.which(tool, path=GPAC_FOLDER)
    if exe is None:
        raise StreamfixError(MISSING[tool])
    return exe


def run(step: str, tool: str, args: list[str], report: Report, length: float = 0) -> str:
    """Run a video tool and return its output. `step` names the work in the error message.

    A terminal or `screen` gets a progress bar from MP4Box, and from FFmpeg when `length`, the video's in seconds, is given.
    """
    progress = (screen is not None or sys.stdout.isatty()) and (tool == "MP4Box" or length > 0)
    if tool == "MP4Box" and not progress:
        args = ["-noprog", *args]
    elif tool == "ffmpeg" and progress:
        args = ["-progress", "pipe:1", "-nostats", *args]
    command = [find(tool), *args]
    pipe = subprocess.PIPE
    with subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=pipe, stderr=pipe, encoding="utf-8", errors="replace"
    ) as process:
        try:
            output, errors = watch(process, tool, length) if progress else process.communicate()
        except BaseException:
            # Ctrl+C: it must be gone before its files can be removed, and leaving the `with` doesn't wait for it.
            process.kill()
            process.wait()
            raise
    # stdout stays out of the report: ffprobe prints metadata tags there.
    messages = re.sub(r"\x1b\[[\d;]*m", "", errors).strip()
    report.add(f"{subprocess.list2cmdline([tool, *args])}\nexit code {process.returncode}\n{messages}".rstrip())
    if process.returncode != 0:
        raise StreamfixError(f"{step} failed. Details are in the report.")
    return output


def watch(process: subprocess.Popen, tool: str, length: float) -> tuple[str, str]:
    """Show a tool's progress while it works. Return its output, without the progress."""
    # FFmpeg reports progress on stdout, MP4Box on stderr.
    watched, other = (process.stderr, process.stdout) if tool == "MP4Box" else (process.stdout, process.stderr)
    assert watched and other
    rest: list[str] = []
    # Read at the same time, or a full pipe would stall the tool.
    reader = Thread(target=lambda: rest.append(other.read()), daemon=True)
    reader.start()
    kept = []
    with status() as show:
        for text in watched:
            percent = read_percent(tool, text, length)
            if percent is None:
                if "secs Interleaving" not in text:  # MP4Box prints it only along with its progress
                    kept.append(text)
            elif percent < 99:
                show("", percent)
            else:  # FFmpeg goes on to move the header, without saying how far it is
                show("finishing...")
    reader.join()
    process.wait()
    return (rest[0], "".join(kept)) if tool == "MP4Box" else ("", rest[0])


def read_percent(tool: str, text: str, length: float) -> int | None:
    """The percent done, if this line of the tool's output tells it."""
    if tool == "MP4Box":  # "ISO File Writing: |===    | (15/100)"
        found = re.search(r"\((\d+)/100\)", text)
        return int(found[1]) if found else None
    found = re.match(r"out_time_us=(\d+)", text)
    return min(100, int(int(found[1]) / 10_000 / length)) if found else None


@contextmanager
def status():
    """Give a function that shows text at the end of the current line, replacing what it showed before.

    The text is removed afterwards. Nothing is shown unless stdout is a terminal, or `screen` takes it.
    """
    shown = ""

    def show(text: str, percent: int | None = None) -> None:
        nonlocal shown
        if screen:
            screen.progress(text, percent)
            return
        if percent is not None:
            text = f"[{'#' * (percent // 10):-<10}] {percent}%"
        if text == shown or not sys.stdout.isatty():
            return
        back = "\b" * len(shown)
        print(back + " " * len(shown) + back + text, end="", flush=True)
        shown = text

    try:
        yield show
    finally:
        show("")
