---
name: debug-video
description: Use when an MP4 won't stream in Telegram Desktop and tg-streamfix found no known issue, could not fix it, or its fixed copy still fails. Handles finding the cause and testing one change at a time.
argument-hint: "<video or report path>"
---

# Debug a video

## Hard rules

- Never change or overwrite the original. Write test copies to a separate folder.
- User plays the videos, not the agent. Never open or decode them. Reading headers and packets is fine.
- Don't guess from codec, frame rate or file size: none of them was the cause by itself so far.
- Video names, paths and reports stay out of commits, issues and PRs: the repo is public.

## 1. Measure

```
tg-streamfix video.mp4 --check --json
```

Command missing → `pip install -e .` in the repo. `notes` in the result → pass them on to the user. Report saved beside the video (`sample_a_report.txt`), only when no known issue was found or the run failed after reading it. Only a report given → it holds the same values, plus top-level boxes and tool output. Header size there is the `size` of the `moov` box. Only the first 50 boxes are listed; `moov` not among them → ask for the video or its `--json` result.

| Value | Tells |
| --- | --- |
| `error` says the file is incomplete | Header or nearly all data missing. Ask user to download again before anything else |
| `cause` `incomplete_file`, `seconds_missing` | Data ends early: cut-off download or first part of a byte split. ffprobe still shows the full duration. Tool keeps the complete part; ask user whether a complete download exists |
| `header.size` | Over 10 MiB files: Telegram Desktop gives up after reading 64 different 128 KB parts (8 MiB) before playback. Header position does not matter for this rule |
| `timing_entries` close to `samples` | Timing takes up the header. Look at `durations`: two neighbours (1501, 1502) → only rounding, a fitting timescale fixes it. Wider spread → really uneven |
| `chunks`, `chunk_groups` close to `samples` | Poor grouping; regroup helps |
| `seek_points`, `largest_seek_gap` of the `vide` track | Few seek points → phone keeps loading after a jump, even though the file plays from the start |
| `has_cuts` | Edit list with cuts; the time check can't handle it |
| Video `duration` 0 in ffprobe's own output | `mdhd` duration 0. Likely cause (tdesktop drops a stream with duration <= 0), not yet confirmed by a playback test. Tool reports `no_video_length` and runs Fix 1. Takes length from `stts`: report streams show 0, `--json` shows length |

Box sizes inside the header, 1 MB or more:

```
ffmpeg -v trace -i video.mp4 2>&1 | grep -E "type:'(stts|ctts|stsc|stsz|stco|co64|stss)'" | grep -E "sz: [0-9]{7,}"
```

`stts` → uneven timing. `stsc`, `stco`, `co64` → poor grouping. `ctts`, `stsz` → normal growth with frame count.

Also in the report: `moof` count above 0 (fragmented MP4) and frame area over 3840 x 2160. Both untested, no fix yet.

## 2. Ask the user

- Does it play locally, and in Telegram after a full download? No → file is damaged or unsupported, not a streaming problem.
- Desktop before download, desktop jump to middle, phone play, phone jump to middle. All four: a file can play everywhere from the start and still fail a phone jump.
- Desktop test counts only if Telegram doesn't already have the file locally.
- `Streaming Error` lines in `%APPDATA%\Telegram Desktop\log.txt` (forks use their own folder). `Generic error in an external library` matched a header that is too big. `End of file`: cause unknown.

## 3. Test one change at a time

Use the full file: short clips hide the problem, because headers grow with length. After each change, measure the copy again. Exit code 0 from FFmpeg or MP4Box doesn't prove it worked.

- Header size, chunks, seek points, duration: `tg-streamfix copy.mp4 --check --json`, compare with the source. Fewer seek points → reject the copy.
- Lossless: hashes of both files must match. Reads packets, doesn't decode:

```
ffmpeg -v error -i video.mp4 -map 0:v -map 0:a? -c copy -f streamhash -hash md5 -
```

- Sync: compare packet `pts_time` of both files. Equal total duration can hide a shift.

Never rebuild from raw HEVC with MP4Box: it keeps only IDR seek points (595 → 1 on a real file) and changes the video hash.

## 4. Finish

Cause stays "likely" until the user's playback test confirms it. Then add the new failure type to `detect.py`, the tests and this skill.
