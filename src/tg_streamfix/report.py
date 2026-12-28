import os
from pathlib import Path


class Report:
    """Technical details for debugging, saved without file names or paths."""

    def __init__(self, video: Path):
        # Paths come before the name they contain. A bare drive has no name.
        secrets = [(str(video), "<video>"), (video.as_posix(), "<video>"), (video.name, "<video>")]
        secrets[2:2] = [(str(video.parent), "<folder>"), (video.parent.as_posix(), "<folder>")]
        self._secrets = [(secret, label) for secret, label in secrets if secret]
        self._parts: list[str] = []

    def add(self, text: str) -> None:
        for secret, label in self._secrets:
            text = text.replace(secret, label)
        self._parts.append(text)

    def save(self) -> str:
        """Save under the next free number and return the path to show the user."""
        folder = Path(os.environ["LOCALAPPDATA"], "tg-streamfix", "reports")
        folder.mkdir(parents=True, exist_ok=True)
        i = 1
        while True:
            name = f"report-{i}.txt"
            try:
                # Mode "x" fails on an existing file, so runs at the same time can't overwrite each other.
                with (folder / name).open("x", encoding="utf-8") as f:
                    f.write("\n\n".join(self._parts) + "\n")
                return rf"%LOCALAPPDATA%\tg-streamfix\reports\{name}"
            except FileExistsError:
                i += 1
