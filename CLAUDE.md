# tg-streamfix

Python CLI. Finds why an MP4 won't stream in Telegram Desktop and writes a fixed copy. FFmpeg and MP4Box do the video work. Fix 1 (faststart), Fix 2 (regroup) and Fix 3 (retime, then regroup) are built; none re-encodes. `--30fps` (`--cpu`) re-encodes first video track, only on request. An incomplete file first has its complete part copied (no joining of parts). A file over 2,000 MiB can be split into parts.

## Commands

```
pip install -e ".[dev]"
mypy src
pytest
tg-streamfix sample_a.mp4
tg-streamfix sample_a.mp4 --check --json
tg-streamfix samples
```

## Layout

- `src/tg_streamfix/boxes.py`: top-level MP4 box reader
- `src/tg_streamfix/tracks.py`: header tables per track: timing entries, chunks, seek points
- `src/tg_streamfix/detect.py`: `Video` (header, streams, tracks), ffprobe reading, decision rules, `HEADER_LIMIT`
- `src/tg_streamfix/fixes.py`: Fix 1 to 3, `--30fps` re-encode, split, checks on the fixed copy and parts, output names, videos in a folder
- `src/tg_streamfix/tools.py`: finds and runs FFmpeg, ffprobe, MP4Box, progress bar
- `src/tg_streamfix/report.py`: report beside the video (`sample_a_report.txt`), no file names, paths or metadata tags inside
- `src/tg_streamfix/cli.py`: arguments, terminal output, `--json` result, `own_window()`
- `src/tg_streamfix/window.py`: the exe's own window: queue, page, dropped and typed paths, closing. Gets progress through `tools.screen`
- `src/tg_streamfix/__main__.py`: PyInstaller entry point (absolute import), `python -m tg_streamfix`
- `src/tg_streamfix/errors.py`: `StreamfixError`, message shown to user as is, exit code 1
- `.claude/skills/debug-video/SKILL.md`: how to find a new cause; new failure type → update detector, tests and skill
- `assets/icon.ico`: exe icon, 16 to 256 px; up to 32 px drawn with wider gaps and without the short dash, or it blurs
- `.github/workflows/ci.yml`: `mypy` and `pytest` on every PR and push to `main`; FFmpeg and MP4Box pinned by URL and checksum; a skipped test fails the run
- `.github/workflows/release.yml`: started by hand on `main` with a version such as `0.2.0`, checks that it has no tag yet, runs `ci.yml`, then builds `tg-streamfix.exe` (PyInstaller version pinned there) and publishes it with SHA-256 file and tag `v` + version

Release: user runs the Release workflow (Actions → Release → Run workflow) and types the version. It sets `version` for that build only and tags `v` + version. `version` in `pyproject.toml` stays `0.0.0.dev0`, so test builds never show a released version. Never create or push tags, or run the Release workflow.

## Rules

### General

- Never change or overwrite the original video.
- Standard library only at runtime.
- Repo is public → dummy names such as `sample_a.mp4` in docs, tests, examples. Never commit videos or reports.
- Tests generate small files; never depend on real videos.
- FFmpeg and MP4Box can exit with 0 and still leave a bad copy → measure the copy, don't trust the exit code.

### Choosing a fix

- Header position, size and a missing video length decide the fix. Don't guess from codec or frame rate.
- `HEADER_LIMIT` is 7 MiB:
  - For files over 10 MiB, Telegram Desktop gives up once it has read 64 different 128 KB parts (8 MiB) before playback starts (`headerWontBeFilled()` in tdesktop `media_streaming_reader.cpp`). Header position does not matter for this rule.
  - The margin covers the few parts read besides the header.
  - Largest header confirmed playing: 6.996 MiB (real video, 2:11:12 of it, after Fix 2).
  - Generated samples with a 7.51 MiB header also played: a small low-bitrate one (Desktop) and a 1080p HEVC 10-bit one at about 1.9 Mbps (Desktop and phone). Limit unchanged until a real file with a 7 to 7.5 MiB header plays (`TODO` at `HEADER_LIMIT`): real frames can need more data before playback.
- Fix 1 can grow the header (FFmpeg may store audio packets one by one) → goes on to Fix 2 and 3 if too big.
- Fix 3 takes one H.264 or HEVC video and one AAC or Opus audio track.

### Incomplete file

- `mdat` running past the end of the file → data ends where the first video or audio sample doesn't fit (`stsz`, `stsc`, `stco`). Header lost or fragmented → error.
- Recover = FFmpeg copy with `-t` at that point, then the usual fixes on the copy. Automatic: the exe window takes no options.
- `-copyts` is needed: without it `-t` counts from the first timestamp and lets a partial packet in when that is later than 0.
- A warning says how much is missing, and keeps the window open.
- No joining of parts: the tool fixes one video.

### Split

- Over `FREE_LIMIT` (2,000 MiB, free upload limit) → ask before any work: one file (Premium) or parts. Over `PREMIUM_LIMIT` (4,000 MiB) → split without asking.
- Can't ask (piped, `--json`) → keep one file and add a note. No flag until someone needs it.
- `--check` never asks.
- Parts cut at seek points by size, not time (bitrate varies): each filled up to `PART_SIZE` (1.90 GB, just under Telegram's free limit: room for header and re-encoding), last one holds the rest. Not equal sizes: user's choice. Then each gets the usual fixes.
- Bot uploading a file over the limit cuts it itself → the header it uploads is not the one the tool built, so a playback test of such a file says nothing about the fix.
- Incomplete file: split only if the recovered part is still over `FREE_LIMIT`.
- Parts leave out cover art and chapters. One part fails → remove the saved ones, or they pass for the whole video.
- `--30fps`: whole video checked before the split. A part already at 30 fps or lower gets the usual fixes, as the frame rate can change along the video.
- Re-encoding aims at a bitrate, so size is not capped → each part is checked against `FREE_LIMIT` again after its fix.
- `-segment_times` count from the start of the video track, not of the file (FFmpeg 6.1 to 9.1 checked; 5.1 counted from the file's start) → `split_times` subtracts the first video seek point.
- Segment muxer drops packets an edit list hides over 1 s before the start → `verify_split` allows that, before time 0 only.
- Open GOP: 2-3 frames at a part's start can't be decoded. Accepted: lossless.

### Missing video length

- Some real files give the video no length (`mdhd` duration 0 → ffprobe: duration 0, no `bit_rate`) → take length from `stts`. Otherwise keep ffprobe's value.
- A copy without a length is rejected.
- Header within limit → Fix 1 even if header at start, cause `no_video_length`: tdesktop `media_streaming_file.cpp` drops a stream with duration <= 0. Likely cause, no playback test yet.

### Timing

- Fix 3, audio: AAC evened out only if its `stts` has over 32,768 entries (`AUDIO_TIMING_LIMIT`, 256 KB).
  - Always evening out → packets a bit closer than 1024 samples drift: 0.095 s on a real 91-minute file with 1,338 entries → copy rejected.
  - Never evening out → adds 1.2 MB to a real file with 163,272 entries.
  - Opus never evened out: its packets have no fixed length.
- Fix 3, video: rounds PTS-DTS, except near half a frame → rounds PTS itself. Rounding everything from PTS put thousands of `sample_c.mp4` frames at the same time.
- A copy with more shared display times than the source is rejected.
- `stts` can time more or fewer samples than `stsz` holds → `stsz` is right. MP4Box can't open a file with fewer → Fix 2 fails, Fix 3 (FFmpeg first) still runs.
- `setts` works in the source track's ticks; `-video_track_timescale` does the conversion. Don't add `time_base`: FFmpeg 7.1 only relabels timestamps, which changes playback speed, newer versions convert them.
- `setts` gives whole source ticks → source ticks longer than the copy's (1/16000 s for 59.94 fps) leave frame lengths uneven: 235,740 entries on a real file. Fix 3 first copies such a file to the finer timescale → 2 entries.

### Seek points

- Every lossless fix must keep all seek points (`stss` entries): a copy that lost them plays from the start, but jumping ahead on a phone keeps loading.
- `--30fps` makes its own → checks max gap of 60 frames (`verify_seek_gap`) instead of count; `libx265` needs `open-gop=0` for that.
- Never rebuild from raw HEVC with MP4Box; it keeps only IDR seek points.

### Folders and output

- Folder → its `.mp4` files by name. Skips subfolders and names ending in `_streamfix`, `_30fps` or `_fixed` (suffix until 0.1.0), also with a number after.
- `--json`: folder → one line per video with its path in `video`. Single video → one indented object without it.
- Folder exit code is 1 if any video failed.
- Report saved only once something was read from the video: a wrong path or empty folder leaves none. Folder without write access → a note instead.
- Progress only when stdout is a terminal. Piped output and `--json` carry none; reports never do.

### Exe window

- Own window (drop, double-click) = frozen, stdin and stdout terminals, console has only the onefile exe's 2 processes. Never from terminal, script, pipe or agent → one video or folder, then exit.
- Shows a queue: videos can be dropped at any time, no Enter needed.
- Takes a folder without Enter only if its path arrived in one piece (dropped): a typed path names its parent folders on the way.
- All fixed or already fine → closes after 5 s, any key stops that. One failed, cancelled or with a problem found (`--check`) → stays open.
- Ctrl+C cancels the current video, never ends the window.
- Fixes run in the main thread, because Ctrl+C arrives there; reading the console and queueing run in threads.
- Long file names wrap, column widths follow the window size. Own `wrap()`, because `textwrap` counts characters and some take two places on screen.
- Mouse selection is on, so errors can be copied. Windows holds back output during a selection, and the fix with it → `draw()` writes nothing while `selecting()`. A plain click selects one character and would look like a freeze → `selecting()` ends it with Esc. A selection keeps the window open.
- Windows 10 console pastes only the first file of a multi-file drop → docs say drag one at a time, drag in their folder, or drop several on the exe icon.
- Draw only characters Consolas has (`√ × ► ○ •`): Windows 10 console can show boxes for others, such as `✓`.
- Version comes from package metadata → exe build needs `--copy-metadata tg-streamfix`, or window crashes at start; `--help` doesn't catch that.

## Decisions

- No settings file, output folder, quality or overwrite options until someone needs them.
- FFmpeg and MP4Box stay separate installs: bundling adds size and licence obligations.
- Fix 3 limits stay until a real file tests more. MKV only if wanted.
- No silent switch from GPU to CPU.

## Playback confirmed by user

| File | Desktop | Phone |
| --- | --- | --- |
| `sample_a.mp4`, unfixed (header at end alone) | Plays | Plays |
| `sample_b.mp4`, `sample_c.mp4`, unfixed | Fails | Plays |
| `sample_b.mp4` after Fix 2, `sample_c.mp4` after Fix 3 | Plays | Plays |
| Real video with 13.6 MiB header, unfixed | Fails | Plays |
| Same video after Fix 3 (5.5 MiB) | Plays | Plays, jump works |
| First 2:11:12 of a real 2,092 MiB video after Fix 2 (6.996 MiB header) | Plays | Plays |

## Full-size sample videos

Real headers get big only in long videos → loop a short clip. `samples/` is not committed. In Git Bash:

```
mkdir -p samples && cd samples
ffmpeg -f lavfi -i testsrc2=size=320x180:rate=30:duration=60 -f lavfi -i sine=duration=60 -c:v libx264 -preset veryfast -b:v 300k -c:a aac -b:a 64k short_a.mp4
ffmpeg -f lavfi -i testsrc2=size=320x180:rate=60000/1001:duration=60 -f lavfi -i sine=duration=60 -c:v libx265 -preset ultrafast -b:v 300k -pix_fmt yuv420p10le -c:a libopus -b:a 64k short_b.mp4
ffmpeg -f lavfi -i testsrc2=size=320x180:rate=60000/1001:duration=60 -f lavfi -i sine=duration=60 -c:v libx265 -x265-params bframes=3 -preset ultrafast -b:v 300k -pix_fmt yuv420p -tag:v hvc1 -c:a aac -b:a 64k short_c.mp4
ffmpeg -stream_loop 81 -i short_a.mp4 -c copy sample_a.mp4
ffmpeg -stream_loop 119 -i short_b.mp4 -c copy sample_b.mp4
ffmpeg -stream_loop 119 -i short_c.mp4 -c copy -video_track_timescale 90000 -bsf:v "setts=pts=PTS+mod(N\,2)*90:dts=DTS+mod(N\,2)*90" sample_c.mp4
```

| File | Header | Fix that works |
| --- | --- | --- |
| `sample_a.mp4` | 5.1 MB, at end | Fix 1 |
| `sample_b.mp4` | 11.1 MB, at end | Fix 2 |
| `sample_c.mp4` | 15.0 MB, at end, uneven timestamps | Fix 3, 6.7 MB (Fix 2 leaves 14.4 MB) |

`sample_c.mp4` has a small gap at each loop. Fix 3 keeps the gaps; largest time shift is 12 ms.
