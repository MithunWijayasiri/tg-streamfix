import pytest

from tg_streamfix.boxes import Box, read_boxes
from tg_streamfix.errors import StreamfixError


def box(kind: bytes, body: bytes = b"") -> bytes:
    return (8 + len(body)).to_bytes(4) + kind + body


def read(tmp_path, data: bytes):
    path = tmp_path / "sample_a.mp4"
    path.write_bytes(data)
    return read_boxes(path)


def test_reads_types_offsets_and_sizes(tmp_path):
    data = box(b"ftyp", b"isom") + box(b"mdat", b"x" * 10) + box(b"moov")
    assert read(tmp_path, data) == [Box("ftyp", 0, 12), Box("mdat", 12, 18), Box("moov", 30, 8)]


def test_reads_64_bit_size(tmp_path):
    large = (1).to_bytes(4) + b"mdat" + (20).to_bytes(8) + b"data"
    assert read(tmp_path, large + box(b"moov")) == [Box("mdat", 0, 20), Box("moov", 20, 8)]


def test_size_zero_runs_to_end_of_file(tmp_path):
    data = box(b"moov") + (0).to_bytes(4) + b"mdat" + b"x" * 10
    assert read(tmp_path, data) == [Box("moov", 0, 8), Box("mdat", 8, 18)]


def test_keeps_video_data_that_is_cut_off(tmp_path):
    data = box(b"moov") + box(b"mdat", b"x" * 10)[:-1]
    assert read(tmp_path, data) == [Box("moov", 0, 8), Box("mdat", 8, 18)]


@pytest.mark.parametrize(
    "data",
    [
        box(b"moov", b"x" * 10)[:-1],
        (4).to_bytes(4) + b"mdat",
        (1).to_bytes(4) + b"mdat" + (8).to_bytes(8),
        box(b"moov") + b"\0\0\0",
    ],
    ids=["truncated", "size-too-small", "64-bit-size-too-small", "trailing-bytes"],
)
def test_rejects_bad_data(tmp_path, data):
    with pytest.raises(StreamfixError, match="incomplete"):
        read(tmp_path, data)
