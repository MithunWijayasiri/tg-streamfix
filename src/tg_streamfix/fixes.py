import itertools
import os
import re
from bisect import bisect_right
from fractions import Fraction
from pathlib import Path

from .detect import Video, read_video
from .errors import StreamfixError
from .report import Report
from .tools import find, run

TRACK_TYPES = ("video", "audio", "subtitle")
# Without -map, FFmpeg keeps only one track per type.
MAPS = ["-map", "0:v?", "-map", "0:a?", "-map", "0:s?"]
MAX_DURATION_CHANGE = 0.1  # seconds
MAX_TIME_SHIFT = 0.05  # seconds a single frame may move
AUDIO_TIMING_LIMIT = 32768  # timing entries, 256 KB of the header
COPY_NAME = re.compile(r"_(streamfix|fixed|30fps)(_\d+)?$")  # what free_output_path() adds; "_fixed" until 0.1.0
SEEK_GAP = 60  # frames between seek points after re-encoding, 2 seconds at 30 fps

GPU_MISSING = "GPU encoding not available. Update the Nvidia driver, or run again with --cpu (very slow)."


def faststart(source: Video, target: Path, report: Report) -> None:
    args = ["-v", "warning", "-i", str(source.path), *MAPS, "-c", "copy", "-movflags", "+faststart", str(target)]
    run("Moving the header", "ffmpeg", args, report, length(source))


def recover(source: Video, target: Path, report: Report) -> None:
    """Copy the part of a cut-off video that is complete."""
    assert source.cut_at is not None
    # -t stops before the first missing packet. Rounded down, so that one can't get in.
    # Without -copyts it would count from the first timestamp, and let one in when that is later than 0.
    seconds = int(source.cut_at * 1000) / 1000
    args = ["-v", "warning", "-copyts", "-i", str(source.path), *MAPS, "-c", "copy", "-t", str(seconds)]
    run("Recovering", "ffmpeg", [*args, "-movflags", "+faststart", str(target)], report, seconds)


def regroup(source: Video, target: Path, report: Report) -> None:
    interleave(source.path, target, report)


def interleave(source: Path, target: Path, report: Report) -> None:
    args = ["-tmp", str(target.parent), "-inter", "1000", str(source), "-out", str(target)]
    run("Regrouping", "MP4Box", args, report)


def retime(source: Video, target: Path, report: Report) -> None:
    """Give every frame the same length, so the header needs one timing entry instead of one per frame."""
    videos = [s for s in source.streams if s["codec_type"] == "video"]
    audios = [s for s in source.streams if s["codec_type"] == "audio"]
    if len(videos) != 1 or len(audios) != 1:
        raise StreamfixError("Cannot rebuild safely: it needs exactly one video and one audio track.")
    [video], [audio] = videos, audios
    if video.get("codec_name") not in ("h264", "hevc") or audio.get("codec_name") not in ("aac", "opus"):
        raise StreamfixError("Cannot rebuild safely: only H.264 or HEVC video with AAC or Opus audio is supported.")

    # avg_frame_rate is skewed by the uneven timing this repairs.
    rate = Fraction(video["r_frame_rate"])
    # 60000/1001 fits a timescale of 60000 exactly. Whole rates such as 25 need a finer one.
    timescale = rate.numerator if rate.denominator > 1 else rate.numerator * 1000
    path, video_base, audio_base = source.path, Fraction(video["time_base"]), Fraction(audio["time_base"])
    if video_base > Fraction(1, timescale) and (1 / (rate * video_base)).denominator > 1:
        # setts can only give whole ticks of its input, and such long ones would leave the frame lengths uneven.
        # Its time_base option can't help: what it does depends on the FFmpeg version.
        path = target.with_name("finer.mp4")
        args = ["-v", "warning", "-i", str(source.path), *MAPS, "-c", "copy", "-video_track_timescale", str(timescale)]
        run("Retiming", "ffmpeg", [*args, str(path)], report, length(source))
        video_base, audio_base = Fraction(1, timescale), Fraction(1, int(audio["sample_rate"]))
    video_frame = 1 / (rate * video_base)
    audio_frame = 1024 / (int(audio["sample_rate"]) * audio_base)

    # A start between two ticks of the new timescale would make the copy's frame lengths round unevenly.
    tick = 1 / (timescale * video_base)

    step = target.with_name("step.mp4")
    args = ["-v", "warning", "-i", str(path), *MAPS, "-c", "copy"]
    args += ["-bsf:v", snap(video_frame, tick)]
    # Packets a bit closer together than audio_frame would drift from the video, so a small table stays as it is.
    # Opus packets have no fixed length, so their table always does.
    big_table = any(t.kind == "soun" and len(t.timing) > AUDIO_TIMING_LIMIT for t in source.tracks)
    if big_table and audio["codec_name"] == "aac":
        args += ["-bsf:a", snap(audio_frame, Fraction(1))]
    args += ["-video_track_timescale", str(timescale)]
    # With FFmpeg's default movie timescale, MP4Box regroups only part of the file.
    run("Retiming", "ffmpeg", [*args, "-movie_timescale", "1000", str(step)], report, length(source))
    target.with_name("finer.mp4").unlink(missing_ok=True)  # as big as the video, so free its space before the next copy
    interleave(step, target, report)


def reencode_gpu(source: Video, target: Path, report: Report) -> None:
    encoder = ["hevc_nvenc", "-preset", "p5", "-rc", "vbr", "-spatial-aq", "1"]
    reencode(source, target, report, ["-hwaccel", "cuda"], encoder)


def reencode_cpu(source: Video, target: Path, report: Report) -> None:
    # Open GOPs would make the distance between seek points vary.
    reencode(source, target, report, [], ["libx265", "-x265-params", "log-level=error:open-gop=0"])


def reencode(source: Video, target: Path, report: Report, decoder: list[str], encoder: list[str]) -> None:
    """Encode the first video track again at 30 fps and about the same bitrate. Other tracks are copied."""
    videos = [s for s in source.streams if s["codec_type"] == "video"]
    video = main_video(source)
    rate = Fraction(video["r_frame_rate"])
    average = video["avg_frame_rate"]  # 0/0 when unknown
    # A video that starts at 30 fps and goes on at 60 reports r_frame_rate 30, so the average is checked too.
    if rate <= 30 and (average == "0/0" or Fraction(average) < 31):
        raise StreamfixError("The video is already 30 fps or lower.")
    bitrate = video_bitrate(source, video)
    find("ffmpeg")  # or the GPU check would blame the GPU
    find("MP4Box")  # fail now, not after a long encode
    if "hevc_nvenc" in encoder:
        check_gpu(report)
    fps = "30000/1001" if rate.denominator == 1001 else "30"

    nth = f"v:{videos.index(video)}"  # cover art can come before the video

    step = target.with_name("step.mp4")
    args = ["-v", "warning", *decoder, "-i", str(source.path), *MAPS, "-c", "copy", f"-c:{nth}", *encoder]
    args += [f"-filter:{nth}", f"fps={fps}", f"-g:{nth}", str(SEEK_GAP), f"-tag:{nth}", "hvc1"]
    args += [f"-b:{nth}", str(bitrate), f"-maxrate:{nth}", str(bitrate * 2), f"-bufsize:{nth}", str(bitrate * 4)]
    # FFmpeg alone can store every audio packet separately, which keeps the header of long videos too big.
    run("Re-encoding", "ffmpeg", [*args, "-movie_timescale", "1000", str(step)], report, length(source))
    interleave(step, target, report)


def length(video: Video) -> float:
    """Seconds, to measure progress against."""
    return max((float(s.get("duration", 0)) for s in video.streams), default=0)


def main_video(source: Video) -> dict:
    """The first video track that is not cover art or a chapter thumbnail."""
    for stream in source.streams:
        if stream["codec_type"] == "video" and not stream["disposition"]["attached_pic"]:
            return stream
    raise StreamfixError("There is no video track to re-encode.")


def check_gpu(report: Report) -> None:
    test = ["-v", "error", "-f", "lavfi", "-i", "color=size=256x256:duration=0.1"]
    try:
        run("Checking the GPU", "ffmpeg", [*test, "-c:v", "hevc_nvenc", "-f", "null", "-"], report)
    except StreamfixError:
        raise StreamfixError(GPU_MISSING) from None


def video_bitrate(source: Video, video: dict) -> int:
    """FFmpeg reports none when the header gives the video no length, so it is what other tracks leave of the file."""
    if "bit_rate" in video:
        return int(video["bit_rate"])
    # Cover art has id 0x0 and never a bitrate.
    others = [s for s in source.streams if s["codec_type"] in ("video", "audio") and s.get("id") != "0x0"]
    others.remove(video)
    seconds = float(video.get("duration", 0))
    if seconds and all("bit_rate" in s for s in others):
        bitrate = int(source.path.stat().st_size * 8 / seconds) - sum(int(s["bit_rate"]) for s in others)
        if bitrate > 0:
            return bitrate
    raise StreamfixError("Cannot re-encode: the bitrate of the video is unknown.")


def snap(frame: Fraction, tick: Fraction) -> str:
    """FFmpeg filter that moves each packet to the nearest multiple of `frame`, given in the track's ticks.

    The multiples count from the first decoding time, rounded to a multiple of `tick`. Two packets never share a decoding slot. Gaps stay, so audio and video can't drift apart.
    """
    start = f"round(STARTDTS/({tick}))*({tick})"
    slot = f"round((DTS-{start})/({frame}))"
    slot = rf"if(N\,max({slot}\,round((PREV_OUTDTS-{start})/({frame}))+1)\,0)"
    # Rounding PTS-DTS keeps frames in step through jittery timestamps. Near half a frame it can put two frames
    # at the same time, as next to a gap, so there the display time is rounded on its own.
    offset = "(PTS-DTS)/({})".format(frame)
    own = rf"max({slot}\,round((PTS-{start})/({frame})))"
    shown = rf"if(gt(abs({offset}-round({offset}))\,0.25)\,{own}\,{slot}+round({offset}))"
    return f"setts=dts={start}+({slot})*({frame}):pts={start}+({shown})*({frame})"


def verify(source: Video, target: Path, report: Report) -> Video:
    """Check a fixed copy against the original. The caller judges the header size."""
    copy = read_video(target, report)
    if copy.cut_at is not None:
        raise StreamfixError("The fixed copy was rejected: its data is cut off.")
    if not copy.header.at_start:
        raise StreamfixError("The fixed copy was rejected: its header is not at the start.")
    if copy.no_length:
        raise StreamfixError("The fixed copy was rejected: its header gives the video no length.")
    for kind in TRACK_TYPES:
        before, after = durations(source.streams, kind), durations(copy.streams, kind)
        if len(before) != len(after):
            raise StreamfixError(f"The fixed copy was rejected: it has {len(after)} of {len(before)} {kind} tracks.")
        if any(abs(a - b) > MAX_DURATION_CHANGE for a, b in zip(before, after)):
            raise StreamfixError(f"The fixed copy was rejected: the length of its {kind} changed.")
    return copy


def verify_recovery(source: Video, copy: Video) -> None:
    """Check that a recovered copy holds everything up to where the data ran out, and nothing after."""
    assert source.cut_at is not None
    if copy.cut_at is not None:
        raise StreamfixError("The fixed copy was rejected: its data is cut off.")
    for kind in TRACK_TYPES:
        before, after = durations(source.streams, kind), durations(copy.streams, kind)
        if len(before) != len(after):
            raise StreamfixError(f"The fixed copy was rejected: it has {len(after)} of {len(before)} {kind} tracks.")
    for kind in ("vide", "soun"):
        before_tracks, after_tracks = ([t for t in v.tracks if t.kind == kind] for v in (source, copy))
        for old, new in zip(before_tracks, after_tracks, strict=True):
            samples = sum(count for count, _ in new.timing)
            if not old.samples_before(source.cut_at - MAX_DURATION_CHANGE) <= samples <= old.samples_before(source.cut_at):
                raise StreamfixError("The fixed copy was rejected: it does not end where the original's data does.")
            # No keys and seek points anyway: no table, so every sample is one.
            wanted = bisect_right(old.keys, samples) if old.keys else min(old.seek_points, samples)
            if new.seek_points < wanted:
                raise StreamfixError("The fixed copy was rejected: seek points are missing.")


def verify_seek_points(source: Video, copy: Video) -> None:
    wanted, kept = seek_points(source), seek_points(copy)
    if kept < wanted:
        raise StreamfixError(f"The fixed copy was rejected: it has {kept} of {wanted} seek points.")


def verify_seek_gap(source: Video, copy: Video) -> None:
    """The re-encoded track has its own seek points, so their number can't be compared with the original."""
    # ffprobe also lists cover art as a video stream, but with id 0x0, as it has no track.
    videos = [s for s in source.streams if s["codec_type"] == "video" and s["id"] != "0x0"]
    reencoded = videos.index(main_video(source))
    before, after = ([t for t in v.tracks if t.kind == "vide"] for v in (source, copy))
    for i, (old, new) in enumerate(zip(before, after, strict=True)):
        if i == reencoded and new.largest_seek_gap > SEEK_GAP:
            gap = new.largest_seek_gap
            raise StreamfixError(f"The fixed copy was rejected: its seek points are up to {gap} frames apart.")
        if i != reencoded and new.seek_points < old.seek_points:
            kept = f"{new.seek_points} of {old.seek_points}"
            raise StreamfixError(f"The fixed copy was rejected: a copied video track has {kept} seek points.")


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
        if kind == "vide" and len(set(after)) < len(set(before)):
            raise StreamfixError("The fixed copy was rejected: some frames would be shown at the same time.")


def durations(streams: list[dict], kind: str) -> list[float]:
    return [float(s.get("duration", 0)) for s in streams if s["codec_type"] == kind]


def seek_points(video: Video) -> int:
    return sum(t.seek_points for t in video.tracks if t.kind == "vide")


def count_other_tracks(streams: list[dict]) -> int:
    return sum(s["codec_type"] not in TRACK_TYPES for s in streams)


def free_output_path(video: Path, suffix: str) -> Path:
    names = itertools.chain([suffix], (f"{suffix}_{i}" for i in itertools.count(2)))
    return next(p for name in names if not (p := video.with_name(f"{video.stem}{name}.mp4")).exists())


def videos_in(folder: Path) -> list[Path]:
    """The MP4s in a folder by name, without subfolders and this tool's own copies."""
    # Not isfile(): it is also false for a broken link or a file without access, which would then go unreported.
    return sorted(
        p
        for p in folder.iterdir()
        if p.suffix.lower() == ".mp4" and not COPY_NAME.search(p.stem) and not os.path.isdir(p)
    )


def expand(path: Path) -> list[Path]:
    """The videos a path stands for. A folder that gives none stays itself, so that handling it says why."""
    try:
        return (os.path.isdir(path) and videos_in(path)) or [path]
    except OSError:
        return [path]
