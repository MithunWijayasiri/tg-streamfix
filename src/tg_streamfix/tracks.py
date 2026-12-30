import os
import struct
from itertools import accumulate, chain, islice, pairwise, repeat
from pathlib import Path
from typing import NamedTuple

from .boxes import Box
from .errors import StreamfixError


class Track(NamedTuple):
    kind: str  # "vide", "soun" and so on
    timescale: int  # ticks per second
    timing: list[tuple[int, int]]  # (number of samples, ticks each one lasts)
    offsets: list[tuple[int, int]]  # (number of samples, ticks between decoding and showing)
    start: float  # seconds the edit list moves the whole track
    has_cuts: bool  # the edit list does more than that, so sample_times() is wrong
    chunks: int
    chunk_groups: int  # table entries needed to say how many samples each chunk holds
    seek_points: int
    largest_seek_gap: int  # samples
    id: int = 0  # ffprobe gives the same number for the track's stream
    keys: tuple[int, ...] = ()  # numbers of the samples that are seek points, from 1; empty without a table
    missing_from: float | None = None  # seconds; the file is cut off before the sample decoded then

    def length(self) -> float:
        """Seconds, going by the timing table."""
        return sum(count * duration for count, duration in self.timing) / self.timescale

    def sample_times(self) -> list[float]:
        """Time each sample is shown or played, in seconds from the start of the video."""
        decoded = accumulate(expand(self.timing), initial=0)
        offsets = chain(expand(self.offsets), repeat(0))
        samples = sum(count for count, _ in self.timing)
        return [self.start + (t + offset) / self.timescale for t, offset in islice(zip(decoded, offsets), samples)]

    def samples_before(self, seconds: float) -> int:
        """Samples decoded before this time."""
        # Rounded: seconds made from a tick count can come back a fraction over it, and take one sample more.
        ticks = round((seconds - self.start) * self.timescale, 3)
        samples = sum(count for count, _ in self.timing)
        return sum(t < ticks for t in islice(accumulate(expand(self.timing), initial=0), samples))

    def summary(self) -> dict:
        """The numbers that explain header size and seeking. Uneven files can have many durations, so 10 are kept."""
        durations = sorted({duration for _, duration in self.timing})
        return {
            "kind": self.kind,
            "samples": sum(count for count, _ in self.timing),
            "chunks": self.chunks,
            "chunk_groups": self.chunk_groups,
            "seek_points": self.seek_points,
            "largest_seek_gap": self.largest_seek_gap,
            "start": self.start,
            "has_cuts": self.has_cuts,
            "timescale": self.timescale,
            "timing_entries": len(self.timing),
            "distinct_durations": len(durations),
            "durations": durations[:10],
        }


def read_tracks(path: Path, boxes: list[Box]) -> list[Track]:
    """Read the header tables that decide how big the header is and where playback can start."""
    moov = next(b for b in boxes if b.type == "moov")
    with path.open("rb") as f:
        end = f.seek(0, os.SEEK_END)
        cut_off = boxes[-1].offset + boxes[-1].size > end
        f.seek(moov.offset)
        header = f.read(moov.size)
    try:
        [(_, body)] = children(header)
        movie_timescale = read_after_dates(dict(children(body))[b"mvhd"])
        traks = (trak for kind, trak in children(body) if kind == b"trak")
        return [read_track(trak, movie_timescale, end if cut_off else None) for trak in traks]
    except (KeyError, struct.error):
        raise StreamfixError("Not a valid MP4, or the file is incomplete (bad header).") from None


def read_track(trak: bytes, movie_timescale: int, end: int | None) -> Track:
    """`end` is the size of a file that was cut off."""
    boxes = dict(children(trak))
    mdia = dict(children(boxes[b"mdia"]))
    stbl = dict(children(dict(children(mdia[b"minf"]))[b"stbl"]))
    timescale = read_after_dates(mdia[b"mdhd"])
    if not timescale:
        raise struct.error
    timing = table(stbl, b"stts", ">II")
    if b"stsz" in stbl:
        timing = fit_timing(timing, struct.unpack_from(">I", stbl[b"stsz"], 8)[0])
    offsets = table(stbl, b"ctts", ">Ii")
    chunks = table(stbl, b"stco", ">I") or table(stbl, b"co64", ">Q")
    chunk_groups = len(table(stbl, b"stsc", ">III"))
    samples = sum(count for count, _ in timing)
    keys: list[int] = []
    if b"stss" in stbl:
        keys = [n for (n,) in table(stbl, b"stss", ">I")]
        seek_points = len(keys)
        largest_gap = max((b - a for a, b in pairwise([*keys, samples + 1])), default=0)
    else:  # playback can start at every sample
        seek_points, largest_gap = samples, min(samples, 1)
    start, has_cuts = read_edits(dict(children(boxes.get(b"edts", b""))), timescale, movie_timescale)
    kind = mdia[b"hdlr"][8:12].decode("latin-1")
    number = read_after_dates(boxes[b"tkhd"])
    track = Track(
        kind, timescale, timing, offsets, start, has_cuts, len(chunks), chunk_groups, seek_points, largest_gap, number
    )._replace(keys=tuple(keys))
    # Only video and audio: a text track for chapters can sit at the very end, and would leave nothing to keep.
    if end is None or kind not in ("vide", "soun"):
        return track
    present = samples_within(stbl, chunks, end)
    if present >= samples:
        return track
    ticks = next(islice(accumulate(expand(timing), initial=0), present, None))
    return track._replace(missing_from=start + ticks / timescale)


def samples_within(stbl: dict[bytes, bytes], chunks: list[tuple], end: int) -> int:
    """Samples from the first one that lie wholly within the first `end` bytes."""
    uniform, count = struct.unpack_from(">II", stbl[b"stsz"], 4)
    sizes = repeat(uniform, count) if uniform else (size for (size,) in table_at(stbl[b"stsz"], 12, count, ">I"))
    present = 0
    # Each row: the first chunk it holds for, from 1, and the samples per chunk.
    for (first, per_chunk, _), (after, _, _) in pairwise([*table(stbl, b"stsc", ">III"), (len(chunks) + 1, 0, 0)]):
        for (offset,) in chunks[first - 1 : after - 1]:
            for size in islice(sizes, per_chunk):
                offset += size
                if offset > end:
                    return present
                present += 1
    return present


def fit_timing(timing: list[tuple[int, int]], samples: int) -> list[tuple[int, int]]:
    """Some files time more or fewer samples than they hold. Do as FFmpeg: drop the extra, repeat the last length."""
    fitted = []
    for count, duration in timing:
        if count := min(count, samples):
            fitted.append((count, duration))
            samples -= count
    if fitted and samples:
        fitted[-1] = (fitted[-1][0] + samples, fitted[-1][1])
    return fitted


def read_after_dates(body: bytes) -> int:
    """The number after the two dates: the timescale in mvhd and mdhd, the track number in tkhd."""
    return struct.unpack_from(">I", body, 20 if body[:1] == b"\1" else 12)[0]


def read_edits(edts: dict[bytes, bytes], timescale: int, movie_timescale: int) -> tuple[float, bool]:
    """Leading empty edits delay the track. The first real edit skips its beginning. Any after that are cuts."""
    start = 0.0
    row = ">Qqi" if edts.get(b"elst", b"")[:1] == b"\1" else ">Iii"
    edits = table(edts, b"elst", row)
    for i, (duration, media_time, _) in enumerate(edits, 1):
        if media_time >= 0:
            return start - media_time / timescale, i < len(edits)
        start += duration / movie_timescale
    return start, False


def children(data: bytes):
    """Yield the type and body of each box inside another box."""
    offset = 0
    while offset + 8 <= len(data):
        size, kind = struct.unpack_from(">I4s", data, offset)
        body = 8
        if size == 1:  # real size is in the 64-bit field after the type
            size = struct.unpack_from(">Q", data, offset + 8)[0]
            body = 16
        elif size == 0:  # box runs to the end
            size = len(data) - offset
        if size < body or offset + size > len(data):
            raise struct.error
        yield kind, data[offset + body : offset + size]
        offset += size


def expand(runs: list[tuple[int, int]]):
    return chain.from_iterable(repeat(value, count) for count, value in runs)


def table(boxes: dict[bytes, bytes], kind: bytes, row: str) -> list[tuple]:
    if kind not in boxes:
        return []
    body = boxes[kind]
    return table_at(body, 8, struct.unpack_from(">I", body, 4)[0], row)


def table_at(body: bytes, start: int, count: int, row: str) -> list[tuple]:
    end = start + count * struct.calcsize(row)
    if end > len(body):
        raise struct.error
    return list(struct.iter_unpack(row, body[start:end]))
