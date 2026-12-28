import struct

import pytest

from tg_streamfix.boxes import read_boxes
from tg_streamfix.errors import StreamfixError
from tg_streamfix.tracks import read_tracks


def box(kind: bytes, *body: bytes) -> bytes:
    data = b"".join(body)
    return (8 + len(data)).to_bytes(4) + kind + data


def table(kind: bytes, row: str, *rows) -> bytes:
    return box(kind, bytes(4), len(rows).to_bytes(4), *(struct.pack(row, *r) for r in rows))


def read(tmp_path, *tables, mdhd=bytes(12) + (1000).to_bytes(4)):
    media = [box(b"mdhd", mdhd), box(b"hdlr", bytes(8), b"vide")]
    moov = box(b"moov", box(b"trak", box(b"mdia", *media, box(b"minf", box(b"stbl", *tables)))))
    path = tmp_path / "sample_a.mp4"
    path.write_bytes(moov)
    return read_tracks(path, read_boxes(path))


def test_reads_tables(tmp_path):
    timing = table(b"stts", ">II", (2, 10), (3, 20))
    seek_points = table(b"stss", ">I", (1,), (3,))
    [track] = read(tmp_path, timing, seek_points, table(b"stco", ">I", (0,), (9,)))
    assert (track.kind, track.timescale, track.chunks) == ("vide", 1000, 2)
    assert (track.seek_points, track.largest_seek_gap) == (2, 3)
    assert track.sample_times() == [0, 0.01, 0.02, 0.04, 0.06]
    assert "5 samples, 2 chunks, 2 seek points (largest gap 3 samples), 2 timing entries" in str(track)


def test_reads_64_bit_tables(tmp_path):
    mdhd = b"\1" + bytes(19) + (90000).to_bytes(4)
    [track] = read(tmp_path, table(b"stts", ">II", (2, 10)), table(b"co64", ">Q", (0,)), mdhd=mdhd)
    assert (track.timescale, track.chunks) == (90000, 1)


def test_every_sample_is_a_seek_point_without_a_table(tmp_path):
    [track] = read(tmp_path, table(b"stts", ">II", (4, 10)))
    assert (track.seek_points, track.largest_seek_gap) == (4, 1)


def test_rejects_bad_header(tmp_path):
    path = tmp_path / "sample_a.mp4"
    path.write_bytes(box(b"moov", box(b"trak")))
    with pytest.raises(StreamfixError, match="bad header"):
        read_tracks(path, read_boxes(path))
