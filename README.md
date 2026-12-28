# tg-streamfix

Fixes MP4 videos that won't stream in Telegram Desktop and ask for a full download instead.

This usually happens because the video's header is too big, or sometimes because it is at the end of the file. tg-streamfix finds the cause and writes a fixed copy, without re-encoding unless you ask for it. Your original file is never changed.

> [!NOTE]
> Work in progress. Fix 3 only handles HEVC video with one AAC audio track so far.

## Install

You need Windows, Python 3.11 or newer, [FFmpeg](https://ffmpeg.org) and [GPAC (MP4Box)](https://gpac.io). GPAC is only used when the header is too big, and for `--30fps`.

```
git clone https://github.com/MithunWijayasiri/tg-streamfix.git
cd tg-streamfix
pip install .
```

## Use

```
> tg-streamfix sample_b.mp4

Checking   header 11.1 MB, at end (limit 7 MB)
           HEVC 10-bit, 59.93 fps, Opus
Fix 2      regroup... 7.0 MB, OK

Saved      sample_b_fixed.mp4
```

Options:

| Option | Effect |
| --- | --- |
| `--check` | Only find the cause, write no video |
| `--json` | Print the result as JSON, for scripts and AI agents |
| `--30fps` | Re-encode the video to 30 fps on an Nvidia GPU. Can't be combined with `--check` |
| `--cpu` | With `--30fps`: use the CPU instead of the GPU (very slow) |

| Problem | Fix |
| --- | --- |
| Header at the end | Fix 1 moves it to the start |
| Header too big | Fix 2 regroups the video data so the header shrinks |
| Still too big | Fix 3 also evens out the frame timing, moving no frame by more than 0.05 seconds |

Use `--30fps` only if these fixes fail. It re-encodes the video to 30 fps (29.97 for sources such as 59.94) as HEVC at about the same bitrate, so quality drops a little. Other video, audio and subtitle tracks are copied as they are. It runs even if the header is fine, but not on videos of 30 fps or lower.

The copy is saved next to the original (`sample_a_fixed.mp4`, or `sample_a_30fps.mp4` with `--30fps`). Before saving, tg-streamfix checks that the header is small enough and at the start, and that no video, audio or subtitle track was lost or changed length. It also checks that you can still jump to as many points in the video as before. A `--30fps` copy gets new jump points instead, checked to be at most 2 seconds apart.

## Reports

If a fix fails or no known issue is found, a report is saved in `%LOCALAPPDATA%\tg-streamfix\reports`. It holds technical details about the video and the commands that were run. File names, folder paths and metadata tags are left out.

If you use Claude Code, the `debug-video` skill in this repo helps to find the cause from there.

## License

[MIT](LICENSE)
