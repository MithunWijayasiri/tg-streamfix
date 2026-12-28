import itertools
from fractions import Fraction
from pathlib import Path

from .detect import Video, read_video
from .errors import StreamfixError
from .report import Report
from .tools import run

TRACK_TYPES = ("video", "audio", "subtitle")
# Without -map, FFmpeg keeps only one track per type.
MAPS = ["-map", "0:v?", "-map", "0:a?", "-map", "0:s?"]
MAX_DURATION_CHANGE = 0.1  # seconds
MAX_TIME_SHIFT = 0.05  # seconds a single frame may move


def faststart(source: Video, target: Path, report: Report) -> None:
    args = ["-v", "warning", "-i", str(source.path), *MAPS, "-c", "copy", "-movflags", "+faststart", str(target)]
    run("Moving the header", "ffmpeg", args, report)


def regroup(source: Video, target: Path, report: Report) -> None:
    interleave(source.path, target, report)


def interleave(source: Path, target: Path, report: Report) -> None:
    args = ["-noprog", "-tmp", str(target.parent), "-inter", "1000", str(source), "-out", str(target)]
    run("Regrouping", "MP4Box", args, report)


def retime(source: Video, target: Path, report: Report) -> None:
    """Give every frame the same length, so the header needs one timing entry instead of one per frame."""
    videos = [s for s in source.streams if s["codec_type"] == "video"]
    audios = [s for s in source.streams if s["codec_type"] == "audio"]
    if len(videos) != 1 or len(audios) != 1:
        raise StreamfixError("Cannot rebuild safely: it needs exactly one video and one audio track.")
    [video], [audio] = videos, audios
    if (video.get("codec_name"), audio.get("codec_name")) != ("hevc", "aac"):
        raise StreamfixError("Cannot rebuild safely: only HEVC video with AAC audio is supported.")

    # avg_frame_rate is skewed by the uneven timing this repairs.
    rate = Fraction(video["r_frame_rate"])
    # 60000/1001 fits a timescale of 60000 exactly. Whole rates such as 25 need a finer one.
    timescale = rate.numerator if rate.denominator > 1 else rate.numerator * 1000
    video_frame = 1 / (rate * Fraction(video["time_base"]))
    audio_frame = 1024 / (int(audio["sample_rate"]) * Fraction(audio["time_base"]))

    step = target.with_name("step.mp4")
    args = ["-v", "warning", "-i", str(source.path), *MAPS, "-c", "copy"]
    args += ["-bsf:v", snap(video_frame), "-bsf:a", snap(audio_frame), "-video_track_timescale", str(timescale)]
    # With FFmpeg's default movie timescale, MP4Box regroups only part of the file.
    run("Retiming", "ffmpeg", [*args, "-movie_timescale", "1000", str(step)], report)
    interleave(step, target, report)


def snap(frame: Fraction) -> str:
    """FFmpeg filter that moves each packet to the nearest multiple of `frame`, given in the track's ticks.

    Two packets never share a slot. Gaps stay, so audio and video can't drift apart.
    """
    slot = f"round((DTS-STARTDTS)/({frame}))"
    slot = rf"if(N\,max({slot}\,round((PREV_OUTDTS-STARTDTS)/({frame}))+1)\,0)"
    return f"setts=dts=STARTDTS+({slot})*({frame}):pts=STARTDTS+({slot}+round((PTS-DTS)/({frame})))*({frame})"


def verify(source: Video, target: Path, report: Report) -> Video:
    """Check a fixed copy against the original. The caller judges the header size."""
    copy = read_video(target, report)
    if not copy.header.at_start:
        raise StreamfixError("The fixed copy was rejected: its header is not at the start.")
    for kind in TRACK_TYPES:
        before, after = durations(source.streams, kind), durations(copy.streams, kind)
        if len(before) != len(after):
            raise StreamfixError(f"The fixed copy was rejected: it has {len(after)} of {len(before)} {kind} tracks.")
        if any(abs(a - b) > MAX_DURATION_CHANGE for a, b in zip(before, after)):
            raise StreamfixError(f"The fixed copy was rejected: the length of its {kind} changed.")
    before, after = seek_points(source), seek_points(copy)
    if after < before:
        raise StreamfixError(f"The fixed copy was rejected: it has {after} of {before} seek points.")
    return copy


def verify_timing(source: Video, copy: Video, report: Report) -> None:
    if any(t.has_cuts for t in source.tracks + copy.tracks if t.kind in ("vide", "soun")):
        raise StreamfixError("The fixed copy was rejected: cuts in its edit list make its timing uncheckable.")
    for kind in ("vide", "soun"):
        [before], [after] = ([t.sample_times() for t in v.tracks if t.kind == kind] for v in (source, copy))
        if len(before) != len(after):
            raise StreamfixError("The fixed copy was rejected: some video or audio data is missing.")
        shift = max((abs(a - b) for a, b in zip(before, after)), default=0)
        report.add(f"Largest time shift, {kind}: {shift:.4f} s")
        if shift > MAX_TIME_SHIFT:
            raise StreamfixError("The fixed copy was rejected: its timing moved too far from the original.")


def durations(streams: list[dict], kind: str) -> list[float]:
    return [float(s.get("duration", 0)) for s in streams if s["codec_type"] == kind]


def seek_points(video: Video) -> int:
    return sum(t.seek_points for t in video.tracks if t.kind == "vide")


def count_other_tracks(streams: list[dict]) -> int:
    return sum(s["codec_type"] not in TRACK_TYPES for s in streams)


def free_output_path(video: Path) -> Path:
    names = itertools.chain(["_fixed"], (f"_fixed_{i}" for i in itertools.count(2)))
    return next(p for name in names if not (p := video.with_name(f"{video.stem}{name}.mp4")).exists())
