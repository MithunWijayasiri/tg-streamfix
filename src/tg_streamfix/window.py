"""The exe's own window: a queue of videos, drawn as one page."""

import ctypes
import math
import msvcrt
import os
import re
import shutil
import sys
import time
import traceback
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass, field
from enum import Enum
from importlib.metadata import version
from io import StringIO
from itertools import zip_longest
from pathlib import Path
from queue import Empty, Queue
from threading import RLock, Thread

from . import tools
from .detect import HEADER_LIMIT
from .fixes import expand

CLOSE_AFTER = 5  # seconds
TYPING_PAUSE = 0.2  # seconds; a dropped path arrives much faster than that

# Only characters that Consolas has: the Windows 10 console shows a box for others.
BIG_LOGO = """\
████████╗ ██████╗   ███████╗████████╗██████╗ ███████╗ █████╗ ███╗   ███╗███████╗██╗██╗  ██╗
╚══██╔══╝██╔════╝   ██╔════╝╚══██╔══╝██╔══██╗██╔════╝██╔══██╗████╗ ████║██╔════╝██║╚██╗██╔╝
   ██║   ██║  ███╗  ███████╗   ██║   ██████╔╝█████╗  ███████║██╔████╔██║█████╗  ██║ ╚███╔╝
   ██║   ██║   ██║  ╚════██║   ██║   ██╔══██╗██╔══╝  ██╔══██║██║╚██╔╝██║██╔══╝  ██║ ██╔██╗
   ██║   ╚██████╔╝  ███████║   ██║   ██║  ██║███████╗██║  ██║██║ ╚═╝ ██║██║     ██║██╔╝ ██╗
   ╚═╝    ╚═════╝   ╚══════╝   ╚═╝   ╚═╝  ╚═╝╚══════╝╚═╝  ╚═╝╚═╝     ╚═╝╚═╝     ╚═╝╚═╝  ╚═╝""".splitlines()
SMALL_LOGO = """\
╔╦╗╔═╗  ╔═╗╔╦╗╦═╗╔═╗╔═╗╔╦╗╔═╗╦═╗ ╦
 ║ ║ ╦  ╚═╗ ║ ╠╦╝║╣ ╠═╣║║║╠╣ ║╔╩╦╝
 ╩ ╚═╝  ╚═╝ ╩ ╩╚═╚═╝╩ ╩╩ ╩╚  ╩╩ ╚═""".splitlines()
CREDIT = f"by Mithun Wijayasiri · github.com/MithunWijayasiri/tg-streamfix · v{version('tg-streamfix')}"
LOGO_COLORS = ["143;220;255", "111;205;251", "80;188;245", "54;169;234", "39;149;218", "31;128;194"]

PLAIN, GREY, RED, GREEN, YELLOW, BLUE, WHITE = "0", "90", "91", "92", "93", "94", "97"

Line = list[tuple[str, str]]  # pieces of text, each with its colour


class State(Enum):
    """What became of a video: its mark, its colour, its name in the summary."""

    WAITING = "•", GREY, "waiting"
    RUNNING = "►", BLUE, "running"
    FIXED = "√", GREEN, "fixed"
    FINE = "○", YELLOW, "already fine"
    FOUND = "!", YELLOW, "with a problem"  # only with --check
    FAILED = "×", RED, "failed"
    CANCELLED = "×", YELLOW, "cancelled"


OPEN = (State.WAITING, State.RUNNING)
GOOD = (State.FIXED, State.FINE)


@dataclass
class Entry:
    path: str
    state: State = State.WAITING
    result: dict = field(default_factory=lambda: {"notes": []})
    step: str = ""
    progress: str = ""
    percent: int | None = None

    def close(self, stopped: State | None = None) -> None:
        """Set the final state from the result. `stopped` is the state if no copy was saved."""
        if self.result.get("output") or self.result.get("parts"):
            self.state = State.FIXED
        else:
            self.state = stopped or (
                State.FAILED if self.result.get("error") else State.FOUND if self.result.get("cause") else State.FINE
            )

    def outcome(self) -> list[tuple[str, str]]:
        """What to say about a finished video, and in which colour."""
        result, color = self.result, self.state.value[1]
        report = result.get("report")
        main = {
            State.FIXED: lambda: "fixed, saved as "
            + ", ".join(Path(path).name for path in result.get("parts") or [result["output"]]),
            State.FINE: lambda: "no known issue found",
            State.FOUND: lambda: result["cause"].replace("_", " "),
            State.FAILED: lambda: f"failed: {result['error']}",
            State.CANCELLED: lambda: "cancelled, nothing was saved",
        }[self.state]()
        lines = [(main, color), *((note, GREY) for note in result["notes"])]
        return [*lines, (f"details in {report}", GREY)] if report else lines


def split_paths(text: str) -> list[str]:
    """The videos named on a typed line.

    Explorer pastes a dropped path, in quotes if it has spaces, and several drops end up side by side.
    """
    # Neither a quote nor a second "X:\" can be part of a Windows path. A network path, "\\server\share", starts a new one
    # after a space or an extension: elsewhere two backslashes can be part of one path.
    parts = re.split(r'"|(?=[A-Za-z]:[\\/])|(?:(?<=\s)|(?<=\.\w{3})|(?<=\.\w{4}))(?=\\\\)', text)
    return [path for part in parts if (path := part.strip())]


def read_console() -> Iterator[str]:
    """What is typed or dropped, as it arrives."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    console = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdin.fileno()))
    # Ctrl+C still works, but keys arrive without Enter and are not shown. The mouse selects text.
    # ENABLE_PROCESSED_INPUT, ENABLE_QUICK_EDIT_MODE, ENABLE_EXTENDED_FLAGS
    kernel32.SetConsoleMode(console, 0x0001 | 0x0040 | 0x0080)
    text, count = ctypes.create_unicode_buffer(1024), ctypes.c_uint32()
    while True:
        if kernel32.ReadConsoleW(console, text, 1024, ctypes.byref(count), None):
            yield ctypes.wstring_at(text, count.value)
        elif (error := ctypes.get_last_error()) != 995:  # ERROR_OPERATION_ABORTED: Ctrl+C
            raise ctypes.WinError(error)


def selecting() -> bool:
    """Whether text is being selected in the console. Ends the one-character selection that a plain click makes."""
    kernel32 = ctypes.windll.kernel32
    info = (ctypes.c_uint32 * 4)()  # CONSOLE_SELECTION_INFO
    kernel32.GetConsoleSelectionInfo(info)
    flags, _, start, end = info
    # CONSOLE_MOUSE_SELECTION without CONSOLE_MOUSE_DOWN: the button is up again. Else it would look like a frozen window.
    if flags & 0x4 and not flags & 0x8 and start == end:
        ctypes.windll.user32.PostMessageW(ctypes.c_void_p(kernel32.GetConsoleWindow()), 0x0100, 0x1B, 0)  # Esc key down
    return bool(flags & 0x1)  # CONSOLE_SELECTION_IN_PROGRESS


def char_width(char: str) -> int:
    return 0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in "WF" else 1


def clip(text: str, width: int) -> str:
    """Cut text to a width on screen, where some characters take two places."""
    if sum(map(char_width, text)) <= width:
        return text
    kept, used = "", 1  # the "…"
    for char in text:
        used += char_width(char)
        if used > width:
            break
        kept += char
    return kept + "…" if width > 0 else ""


def wrap(text: str, width: int) -> list[str]:
    """Break text into lines of a width on screen, at spaces if possible. textwrap counts characters, not their width."""
    text, lines = re.sub(r"[\t\r\n]", " ", text), []
    while sum(map(char_width, text)) > width:
        used = end = 0
        while (used := used + char_width(text[end])) <= width:
            end += 1
        space = text.rfind(" ", 1, end + 1)
        # A word too long for any line, such as a path, starts on this one.
        if space > 0 and sum(map(char_width, text[space + 1 :].split(" ")[0])) <= width:
            end = space
        lines.append(text[:end])
        text = text[end:].lstrip(" ")
    return [*lines, text]


def pad(text: str, width: int) -> str:
    text = clip(text, width)
    return text + " " * (width - sum(map(char_width, text)))


class Window(tools.Screen):
    """Fixes the queued videos one by one while more can be dropped in.

    `handle` fixes one video and fills its result. It runs in the main thread, where Ctrl+C arrives.
    """

    def __init__(self, handle: Callable[[str, dict], object]):
        self.handle = handle
        self.out = sys.stdout  # sys.stdout itself is redirected during a fix
        self.queue: list[Entry] = []
        self.keys: Queue[str] = Queue()
        self.typed = ""
        self.question: list[str] | None = None
        self.answer: str | None = None
        self.hold = False  # a key or Ctrl+C keeps the window open
        self.countdown: int | None = None
        self.shown: object = None
        self.closed = False
        self.lock = RLock()

    def run(self, videos: list[str]) -> None:
        """Returns when the window should close."""
        self.add(videos)
        tools.screen = self
        # A page of its own, without scrollbar and cursor.
        self.out.write("\033]0;tg-streamfix\a\033[?1049h\033[?25l")
        for work in (self.read, self.listen):
            Thread(target=work, daemon=True).start()
        try:
            while True:
                try:
                    if not self.wait():
                        return
                    self.fix_next()
                except KeyboardInterrupt:
                    self.hold = True
                    for entry in self.queue:
                        if entry.state is State.RUNNING:
                            entry.close(State.CANCELLED)
        finally:
            tools.screen = None
            with self.lock:
                self.closed = True
                self.out.write("\033[?25h\033[?1049l")
                self.out.flush()

    def add(self, videos: list[str]) -> None:
        self.queue += [Entry(str(path)) for video in videos for path in expand(Path(video))]

    def wait(self) -> bool:
        """Wait for a video. False if the window should close instead."""
        close_at = None
        # An incomplete file is fixed, but its warning must be seen.
        if self.queue and all(e.state in GOOD and e.result.get("seconds_missing") is None for e in self.queue):
            close_at = time.monotonic() + CLOSE_AFTER
        try:
            while not any(entry.state is State.WAITING for entry in self.queue):
                if selecting():
                    self.hold = True
                if self.hold or self.typed:
                    close_at = None
                left = None if close_at is None else math.ceil(close_at - time.monotonic())
                if left is not None and left <= 0:
                    return False
                self.countdown = left
                self.draw()
                time.sleep(0.05)
            return True
        finally:
            self.countdown = None

    def fix_next(self) -> None:
        entry = next(entry for entry in self.queue if entry.state is State.WAITING)
        entry.state = State.RUNNING
        self.draw()
        printed = StringIO()
        try:
            with redirect_stdout(printed), redirect_stderr(printed):
                self.handle(entry.path, entry.result)
        except SystemExit:  # bad options; argparse has said why
            entry.result["error"] = (printed.getvalue().strip().splitlines() or ["bad options"])[-1]
        except Exception as error:
            place = traceback.extract_tb(error.__traceback__)[-1]
            entry.result["error"] = f"{error!r} in {Path(place.filename).name}, line {place.lineno}"
        entry.close()
        self.hold = False

    def step(self, text: str) -> None:
        for entry in self.queue:
            if entry.state is State.RUNNING:
                entry.step = text
        self.draw()

    def progress(self, text: str, percent: int | None) -> None:
        for entry in self.queue:
            if entry.state is State.RUNNING:
                entry.progress, entry.percent = text, percent
        self.draw()

    def ask(self, question: list[str]) -> str:
        self.step("Waiting for your choice")
        self.answer, self.question = None, question
        try:
            while self.answer is None:
                self.draw()
                time.sleep(0.05)
            return self.answer
        finally:
            self.question = None

    def read(self) -> None:
        for text in read_console():
            self.keys.put(text)

    def listen(self) -> None:
        """Queue what is dropped or typed, also during a fix."""
        checked = ""
        dropped = False
        while not self.closed:
            try:
                text = self.keys.get(timeout=TYPING_PAUSE)
            except Empty:
                # A dropped path has no Enter after it. One still being typed names no file yet.
                # Checked once per change: a network path can take seconds.
                if self.typed != checked:
                    checked = self.typed
                    videos = split_paths(checked)
                    # Not Path.is_file(): before Python 3.14 it can raise, for example without access, and end this thread.
                    # Only the last one: text left from before must not hold up a dropped video.
                    # A folder only if dropped: one being typed names its parent folders on the way.
                    if videos and (os.path.isfile(videos[-1]) or dropped and os.path.isdir(videos[-1])):
                        self.add(videos)
                        self.typed = checked = ""
                self.draw()  # also when the window was resized
                continue
            self.hold = True
            # A held key arrives as "22". A dropped path is never just these.
            if self.question and set(text) in ({"1"}, {"2"}):
                self.answer = text[0]
                continue
            dropped = len(text) > 2  # typed keys arrive one by one
            for char in text:
                if char == "\r":
                    self.add(split_paths(self.typed))
                    self.typed = ""
                elif char == "\b":
                    self.typed = self.typed[:-1]
                elif char.isprintable():
                    self.typed += char
            self.draw()

    def draw(self) -> None:
        with self.lock:
            # Windows holds back output until the selection ends, and with it the fix.
            if selecting():
                return
            size = shutil.get_terminal_size()
            lines = self.page(size.columns - 1, size.lines)  # a full last column could wrap
            if self.closed or (size, lines) == self.shown:
                return
            text = "\n".join("".join(f"\033[{color}m{part}" for part, color in line) + "\033[0m\033[K" for line in lines)
            self.out.write(f"\033[H{text}\033[J")
            self.out.flush()
            self.shown = size, lines

    def page(self, width: int, height: int) -> list[Line]:
        rule: Line = [("─" * width, GREY)]
        top: list[Line] = [[]]
        logo = BIG_LOGO if width > len(BIG_LOGO[0]) + 2 and height >= 24 else SMALL_LOGO
        colors = LOGO_COLORS[:: len(LOGO_COLORS) // len(logo)]
        top += [[("  " + text, f"38;2;{color}")] for text, color in zip(logo, colors)]
        top += [[(f"  {CREDIT}", GREY)], []]
        top += [[("  Makes MP4s stream in Telegram. Your originals are never changed.", PLAIN)], rule]
        bottom = [rule, *self.footer()]
        if self.queue:
            done = sum(entry.state not in OPEN for entry in self.queue)
            top += [[(" QUEUE", WHITE), (f"   {done} of {len(self.queue)} done", PLAIN)], []]
            middle = [*self.rows(width, height - len(top) - len(bottom) - 1), []]
        else:
            hint = "  You can add more at any time, also while one is being fixed."
            middle = [[], [("  Drag a video or a folder into this window.", WHITE)], [(hint, GREY)], []]
        lines = []
        for line in [*top, *middle, *bottom][:height]:
            left, cut = width, []
            for text, color in line:
                text = clip(text, left)
                left -= sum(map(char_width, text))
                cut.append((text, color))
            lines.append(cut)
        return lines

    def footer(self) -> list[Line]:
        lines: list[Line] = []
        states = [entry.state for entry in self.queue]
        if question := self.question:
            lines += [[(" " + text, YELLOW)] for text in question]
            lines.append([(" Press 1 or 2.", WHITE)])
        elif any(state in OPEN for state in states):
            lines.append([(" Drag more videos here at any time. Ctrl+C cancels the current one.", GREY)])
        elif not states:
            lines.append([(" Close the window to quit.", GREY)])
        else:
            total: Line = [(" DONE ", WHITE)]
            for state in State:
                if count := states.count(state):
                    total.append((f"   {count} {state.value[2]}", state.value[1]))
            lines.append(total)
            if self.countdown is not None:
                keep = "Press any key or drag in a video to keep the window open."
                lines.append([(f" Closing in {self.countdown}... ", PLAIN), (keep, GREY)])
            else:
                lines.append([(" Drag in more videos or close the window. Select text and press Enter to copy.", GREY)])
        # The console passes on only the first path, so the others can't be reported as missing.
        hint = " Windows 10 takes only the first of several dragged together. Drag in their folder instead."
        lines.append([(hint, GREY)])
        if self.typed:
            lines.append([(" > " + self.typed, WHITE), ("   Enter adds it", GREY)])
        return lines

    def rows(self, width: int, height: int) -> list[Line]:
        """The queue. If it doesn't fit, the current video and the failed ones go first."""
        longest = max(sum(map(char_width, Path(entry.path).name)) for entry in self.queue)
        # Names may take half the window, or all that a step and its full progress bar leave free.
        name_width = max(16, min(longest, max(width // 2 - 5, width - 69)))
        blocks = [self.block(entry, name_width, width) for entry in self.queue]
        if sum(map(len, blocks)) > height:
            blocks = [self.block(entry, name_width, width, short=True) for entry in self.queue]
        if sum(map(len, blocks)) <= height:
            return [line for block in blocks for line in block]
        states = [entry.state for entry in self.queue]
        current = next((i for i, state in enumerate(states) if state in OPEN), len(states) - 1)
        order = sorted(
            range(len(blocks)),
            key=lambda i: (states[i] is not State.RUNNING, states[i] in (*GOOD, State.WAITING), abs(i - current)),
        )
        shown: set[int] = set()
        left = height - 1  # the line that counts the others
        if states[order[0]] is State.RUNNING or min(map(len, blocks)) > left:
            blocks[order[0]] = blocks[order[0]][: max(1, left)]  # part of a very long name is better than nothing
        for i in order:
            if len(blocks[i]) > left:
                continue
            shown.add(i)
            left -= len(blocks[i])
        lines = [line for i in sorted(shown) for line in blocks[i]]
        return [*lines, [(f"   … {len(blocks) - len(shown)} more not shown", GREY)]]

    def block(self, entry: Entry, name_width: int, width: int, short: bool = False) -> list[Line]:
        """The name on the left, what happens to the video on the right, each on as many lines as it needs."""
        mark, color, _ = entry.state.value
        name_color = {State.WAITING: GREY, State.RUNNING: WHITE}.get(entry.state, PLAIN)
        space = max(10, width - name_width - 5)
        if entry.state is State.WAITING:
            texts: list[Line] = [[("waiting", GREY)]]
        elif entry.state is State.RUNNING:
            texts = self.running(entry, space)
        else:
            texts = [[(part, color)] for text, color in entry.outcome() for part in wrap(text, space)]
            report = next((i for i, [(text, _)] in enumerate(texts) if text.startswith("details in")), len(texts) - 1)
            if short and report > 3:  # cut a long reason, but keep every line of the report's path
                texts = [*texts[:2], [*texts[2], ("…", GREY)], *texts[report:]]
        names = wrap(Path(entry.path).name, name_width)
        return [
            [(f" {' ' if i else mark} ", color), (pad(name or "", name_width) + "  ", name_color), *(text or [])]
            for i, (name, text) in enumerate(zip_longest(names, texts))
        ]

    def running(self, entry: Entry, space: int) -> list[Line]:
        line: Line = [(pad(entry.step or "reading the video...", 29), PLAIN)]
        if entry.step and entry.percent is not None:
            bar = max(0, min(30, space - 29 - 5))
            full = bar * entry.percent // 100
            line += [("█" * full, BLUE), ("░" * (bar - full), GREY), (f" {entry.percent:3}%", PLAIN)]
        elif entry.step:
            line.append((entry.progress, GREY))
        lines = [line]
        if header := entry.result.get("header"):
            size, position = header["size"] / 1024 / 1024, "at start" if header["at_start"] else "at end"
            limit = HEADER_LIMIT // 1024 // 1024
            lines.append([(f"header {size:.1f} MB, {position} (limit {limit} MB)", GREY)])
        return lines
