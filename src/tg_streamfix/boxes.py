import os
from pathlib import Path
from typing import NamedTuple

from .errors import StreamfixError


class Box(NamedTuple):
    type: str
    offset: int
    size: int


def read_boxes(path: Path) -> list[Box]:
    """Read the top-level boxes of an MP4 without loading their contents.

    The last box of a file that was cut off can be an `mdat` with a size that runs past the end.
    """
    boxes = []
    with path.open("rb") as f:
        end = f.seek(0, os.SEEK_END)
        offset = 0
        while offset < end:
            f.seek(offset)
            header = f.read(16)
            size = int.from_bytes(header[:4])
            min_size = 8
            if size == 1:  # real size is in the 64-bit field after the type
                size = int.from_bytes(header[8:16])
                min_size = 16
            elif size == 0:  # box runs to the end of the file
                size = end - offset
            if size < min_size or (offset + size > end and header[4:8] != b"mdat"):
                raise StreamfixError(f"Not a valid MP4, or the file is incomplete (bad data at byte {offset}).")
            boxes.append(Box(header[4:8].decode("latin-1"), offset, size))
            offset += size
    return boxes
