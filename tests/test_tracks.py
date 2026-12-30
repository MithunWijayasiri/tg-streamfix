import struct

import pytest

from tg_streamfix.boxes import read_boxes
from tg_streamfix.errors import StreamfixError
from tg_streamfix.tracks import Track, read_tracks


def box(kind: bytes, *body: bytes) -> bytes:
    data = b"".join(body)
    return (8 + len(data)).to_bytes(4) + kind + data


def table(kind: bytes, row: str, *rows) -> bytes:
    return box(kind, bytes(4), len(rows).to_bytes(4), *(struct.pack(row, *r) for r in rows))


def large_box(kind: bytes, *body: bytes) -> bytes:
    data = b"".join(body)
    return (1).to_bytes(4) + kind + (16 + len(data)).to_bytes(8) + data


TIMESCALE = bytes(12) + (1000).to_bytes(4)


def read(tmp_path, *tables, mdhd=TIMESCALE, edits=b"", outer=box):
    media = [box(b"mdhd", mdhd), box(b"hdlr", bytes(8), b"vide")]
    header = box(b"tkhd", bytes(12) + (1).to_bytes(4))
    trak = outer(b"trak", header, edits, box(b"mdia", *media, box(b"minf", box(b"stbl", *tables))))
    moov = outer(b"moov", box(b"mvhd", bytes(12) + (100).to_bytes(4)), trak)
    path = tmp_path / "sample_a.mp4"
    path.write_bytes(moov)
    return read_tracks(path, read_boxes(path))


def test_reads_tables(tmp_path):
    timing = table(b"stts", ">II", (2, 10), (3, 20))
    seek_points = table(b"stss", ">I", (1,), (3,))
    chunks = [table(b"stco", ">I", (0,), (9,)), table(b"stsc", ">III", (1, 5, 1))]
    [track] = read(tmp_path, timing, seek_points, *chunks)
    assert (track.kind, track.timescale, track.chunks, track.chunk_groups) == ("vide", 1000, 2, 1)
    assert (track.seek_points, track.largest_seek_gap) == (2, 3)
    assert track.sample_times() == [0, 0.01, 0.02, 0.04, 0.06]
    summary = track.summary()
    assert (summary["samples"], summary["timing_entries"], summary["durations"]) == (5, 2, [10, 20])


@pytest.mark.parametrize(
    ("samples", "timing"),
    [(7, [(2, 10), (5, 20)]), (4, [(2, 10), (2, 20)]), (2, [(2, 10)])],
    ids=["too-few-timed", "too-many-timed", "whole-entry-extra"],
)
def test_times_only_the_samples_that_exist(tmp_path, samples, timing):
    sizes = box(b"stsz", bytes(8), samples.to_bytes(4))
    [track] = read(tmp_path, table(b"stts", ">II", (2, 10), (3, 20)), sizes)
    assert track.timing == timing


@pytest.mark.parametrize(
    ("missing", "missing_from"), [(0, None), (1, 0.06), (25, 0.02)], ids=["whole", "last-sample", "second-chunk"]
)
def test_finds_where_a_cut_off_file_runs_out(tmp_path, missing, missing_from):
    # Two chunks of 10-byte samples, two and then three, from byte 1000 and 2000. The file ends at byte 2030.
    timing = table(b"stts", ">II", (2, 10), (3, 20))
    sizes = box(b"stsz", bytes(4), (10).to_bytes(4), (5).to_bytes(4))
    chunks = [table(b"stco", ">I", (1000,), (2000,)), table(b"stsc", ">III", (1, 2, 1), (2, 3, 1))]
    path = tmp_path / "sample_a.mp4"
    [track] = read(tmp_path, timing, sizes, *chunks)
    header = path.read_bytes()
    end = 2030 - missing
    mdat = (end - len(header) + min(missing, 1)).to_bytes(4) + b"mdat"
    path.write_bytes((header + mdat).ljust(end, b"x"))
    [track] = read_tracks(path, read_boxes(path))
    assert track.missing_from == missing_from


def test_sample_at_the_cut_is_not_before_it():
    # 64064 / 60000 * 60000 gives a fraction over 64064.
    track = Track("vide", 60000, [(100, 1001)], [], 0, False, 1, 1, 100, 1)
    assert track.samples_before(64064 / 60000) == 64


def test_reads_64_bit_tables(tmp_path):
    mdhd = b"\1" + bytes(19) + (90000).to_bytes(4)
    [track] = read(tmp_path, table(b"stts", ">II", (2, 10)), table(b"co64", ">Q", (0,)), mdhd=mdhd)
    assert (track.timescale, track.chunks) == (90000, 1)


def test_every_sample_is_a_seek_point_without_a_table(tmp_path):
    [track] = read(tmp_path, table(b"stts", ">II", (4, 10)))
    assert (track.seek_points, track.largest_seek_gap) == (4, 1)


def test_sample_times_include_offsets_and_edit_list(tmp_path):
    timing, offsets = table(b"stts", ">II", (3, 10)), table(b"ctts", ">Ii", (1, 20), (1, 40), (1, -10))
    # Half a second of nothing (at 100 ticks per second), then skip the first 20 ms.
    edits = box(b"edts", table(b"elst", ">Iii", (50, -1, 1), (100, 20, 1)))
    [track] = read(tmp_path, timing, offsets, edits=edits)
    assert track.sample_times() == pytest.approx([0.5, 0.53, 0.49])
    assert not track.has_cuts


def test_finds_cuts_in_edit_list(tmp_path):
    edits = box(b"edts", table(b"elst", ">Iii", (10, 0, 1), (10, 200, 1)))
    [track] = read(tmp_path, table(b"stts", ">II", (30, 10)), edits=edits)
    assert track.has_cuts


def test_reads_boxes_with_64_bit_size(tmp_path):
    [track] = read(tmp_path, table(b"stts", ">II", (2, 10)), outer=large_box)
    assert track.timing == [(2, 10)]


@pytest.mark.parametrize(
    "stbl",
    [
        box(b"stss", bytes(4), (2).to_bytes(4), (1).to_bytes(4)),
        (99).to_bytes(4) + b"stss" + bytes(8),
    ],
    ids=["fewer-rows-than-declared", "longer-than-its-parent"],
)
def test_rejects_cut_off_tables(tmp_path, stbl):
    with pytest.raises(StreamfixError, match="bad header"):
        read(tmp_path, stbl)


def test_rejects_timescale_of_zero(tmp_path):
    with pytest.raises(StreamfixError, match="bad header"):
        read(tmp_path, table(b"stts", ">II", (2, 10)), mdhd=bytes(16))


def test_rejects_missing_boxes(tmp_path):
    path = tmp_path / "sample_a.mp4"
    path.write_bytes(box(b"moov", box(b"mvhd", TIMESCALE), box(b"trak")))
    with pytest.raises(StreamfixError, match="bad header"):
        read_tracks(path, read_boxes(path))
