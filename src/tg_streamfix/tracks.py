import struct
from itertools import accumulate, chain, pairwise, repeat
from pathlib import Path
from typing import NamedTuple

from .boxes import Box
from .errors import StreamfixError


class Track(NamedTuple):
    kind: str  # "vide", "soun" and so on
    timescale: int  # ticks per second
    timing: list[tuple[int, int]]  # (number of samples, ticks each one lasts)
    chunks: int
    seek_points: int
    largest_seek_gap: int  # samples

    def sample_times(self) -> list[float]:
        """Decode time of each sample in seconds, counted from the first one."""
        ticks = chain.from_iterable(repeat(duration, count) for count, duration in self.timing)
        return [t / self.timescale for t in accumulate(ticks, initial=0)][:-1]

    def __str__(self) -> str:
        durations = sorted({duration for _, duration in self.timing})
        shown = ", ".join(map(str, durations[:10])) + (", ..." if len(durations) > 10 else "")
        return (
            f"{self.kind}: {sum(count for count, _ in self.timing)} samples, {self.chunks} chunks, "
            f"{self.seek_points} seek points (largest gap {self.largest_seek_gap} samples), "
            f"{len(self.timing)} timing entries at {self.timescale} ticks per second, durations: {shown}"
        )


def read_tracks(path: Path, boxes: list[Box]) -> list[Track]:
    """Read the header tables that decide how big the header is and where playback can start."""
    moov = next(b for b in boxes if b.type == "moov")
    with path.open("rb") as f:
        f.seek(moov.offset)
        header = f.read(moov.size)
    try:
        start = 16 if header[:4] == b"\0\0\0\1" else 8  # 64-bit size, see read_boxes
        return [read_track(trak) for kind, trak in children(header[start:]) if kind == b"trak"]
    except (KeyError, struct.error):
        raise StreamfixError("Not a valid MP4, or the file is incomplete (bad header).") from None


def read_track(trak: bytes) -> Track:
    mdia = dict(children(dict(children(trak))[b"mdia"]))
    stbl = dict(children(dict(children(mdia[b"minf"]))[b"stbl"]))
    version = mdia[b"mdhd"][0]
    timescale = struct.unpack_from(">I", mdia[b"mdhd"], 20 if version == 1 else 12)[0]
    timing = table(stbl, b"stts", ">II")
    chunks = table(stbl, b"stco", ">I") or table(stbl, b"co64", ">Q")
    samples = sum(count for count, _ in timing)
    # Without this table, playback can start at every sample.
    keys = [n for (n,) in table(stbl, b"stss", ">I")] if b"stss" in stbl else range(1, samples + 1)
    largest_gap = max((b - a for a, b in pairwise([*keys, samples + 1])), default=0)
    return Track(mdia[b"hdlr"][8:12].decode("latin-1"), timescale, timing, len(chunks), len(keys), largest_gap)


def children(data: bytes):
    """Yield the type and body of each box inside another box."""
    offset = 0
    while offset + 8 <= len(data):
        size, kind = struct.unpack_from(">I4s", data, offset)
        if size < 8:
            raise struct.error
        yield kind, data[offset + 8 : offset + size]
        offset += size


def table(stbl: dict[bytes, bytes], kind: bytes, row: str) -> list[tuple]:
    if kind not in stbl:
        return []
    body = stbl[kind]
    count = struct.unpack_from(">I", body, 4)[0]
    return list(struct.iter_unpack(row, body[8 : 8 + count * struct.calcsize(row)]))
