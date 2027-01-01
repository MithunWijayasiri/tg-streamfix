# tg-streamfix

Fixes MP4 videos that won't stream in Telegram Desktop and ask for a full download instead.

This usually happens because the video's header is too big, or sometimes because it is at the end of the file or gives no video length. tg-streamfix finds the cause and writes a fixed copy, without re-encoding unless you ask for it. Your original file is never changed.

![Three videos dragged with the mouse from a folder into the tg-streamfix window, which fixes them one after another](assets/preview.gif)

## What it does

Telegram Desktop can play a video while it downloads, but gives up if the MP4's header (its index of the video) is too big. tg-streamfix checks the header, applies the lightest fix that works and saves the result as a new file.

A video over 2 GB can only be uploaded whole with Telegram Premium, so tg-streamfix asks whether to keep one file or [split it](#videos-over-2-gb).

It also fixes an MP4 whose end is missing, such as the first part of a file that was split: it keeps the complete part, as long as the header is at the start.

## Install

You need Windows, [FFmpeg](https://ffmpeg.org) and [GPAC (MP4Box)](https://gpac.io). GPAC is only used when the header is too big, and for `--30fps`. To install both:

```
winget install --id Gyan.FFmpeg
winget install --id GPAC.GPAC
```

If you use a terminal, open a new one afterwards. The old one won't find FFmpeg.

Then download `tg-streamfix.exe` from the [Releases page](https://github.com/MithunWijayasiri/tg-streamfix/releases). You don't need Python.

The exe is not signed, so Windows may warn you about an "unknown publisher" when you first run it.

To check that the download is intact, also download `tg-streamfix.exe.sha256` and run this in PowerShell, in the folder with both files:

```
(Get-FileHash tg-streamfix.exe).Hash -eq (-split (Get-Content tg-streamfix.exe.sha256))[0]
```

It prints `True` if the file is fine. If it prints `False`, download it again.

### Install from source

With Python 3.11 or newer, you can install it as a command instead:

```
git clone https://github.com/MithunWijayasiri/tg-streamfix.git
cd tg-streamfix
pip install .
```

## Use

### The exe

1. Open `tg-streamfix.exe`.
2. Drag a video or a folder into the window. It joins the queue and starts by itself.
3. Drag in more whenever you like, also while one is being fixed.

```
 QUEUE   1 of 3 done

 √ sample_a.mp4      fixed, saved as sample_a_streamfix.mp4
 ► sample_b.mp4      Fix 2: regroup               ████████████░░░░░░░░░░░░░░░░░░  42%
                     header 11.1 MB, at end (limit 7 MB)
 • sample_c.mp4      waiting
```

Drag videos into the window one at a time: on Windows 10 it takes only the first of several dragged together. To add several at once, drag in their folder, or select them and drop them on the `tg-streamfix.exe` icon in Explorer.

A folder adds every MP4 directly in it. Subfolders are skipped, and so are files whose names end like this tool's own copies, such as `sample_a_streamfix.mp4`.

Videos are done one after another, and a failure does not stop the others. Ctrl+C cancels the current video. When all are done and none failed, was cancelled or was incomplete, the window closes after 5 seconds. With `--check`, it also stays open if a problem was found. Press any key to keep it open.

To copy text such as an error, select it with the mouse and press Enter. While text is selected, the page stands still, but the fix goes on.

For a video over 2 GB, the window asks what to do: press 1 or 2. See [Videos over 2 GB](#videos-over-2-gb).

The exe window uses no options unless you start it with some, for example from a shortcut with `--30fps` added to its target. They then apply to every video in that window.

### Terminal

With the downloaded exe, type `.\tg-streamfix.exe` instead of `tg-streamfix`, in the folder that holds it:

```
> tg-streamfix sample_b.mp4

Checking   header 11.1 MB, at end (limit 7 MB)
           HEVC 10-bit, 59.93 fps, Opus
Fix 2      regroup... 7.0 MB, OK

Saved      sample_b_streamfix.mp4
```

To fix every MP4 in a folder, name the folder instead of a video. A summary at the end counts the fixed, already fine and failed ones (with `--check`, also those with a problem), and the exit code is 1 if any failed.

A progress bar shows while FFmpeg or MP4Box works, but not when the output is piped or with `--json`.

### Videos over 2 GB

Without Telegram Premium, an upload can be up to 2 GB. For a bigger video, tg-streamfix asks before it starts:

```
This video is over 2 GB.
1  keep one file (Telegram Premium, up to 4 GB)
2  split into parts under 2 GB
```

Splitting cuts the video at jump points, without re-encoding, then fixes each part as needed. Each part is filled up to about 1.90 GB, just under Telegram's free upload limit, and the last one holds the rest. They are saved as `sample_a_part1_streamfix.mp4`, `sample_a_part2_streamfix.mp4` and so on. Before saving, it checks that the parts hold the video and audio, still in sync. If one part fails, none is saved. With `--30fps`, a part that is already at 30 fps or lower is not re-encoded.

Cover art and chapters are left out. With some videos, a few frames at the start of a part don't show. Splitting needs free disk space of about twice the video's size, or three times for an incomplete file.

Over 4 GB, the video is split without asking. When tg-streamfix can't ask (piped output or `--json`), it keeps one file and says so.

### Options

| Option | Effect |
| --- | --- |
| `--check` | Only find the cause, write no video |
| `--json` | Print the result as JSON, for scripts and AI agents. For a folder: one line per video, with its path in `video` |
| `--30fps` | Re-encode the video to 30 fps on an Nvidia GPU. Can't be combined with `--check` |
| `--cpu` | With `--30fps`: use the CPU instead of the GPU (very slow) |

## What each fix does

| Problem | Fix |
| --- | --- |
| File is incomplete | The complete part is copied first, up to where the data runs out, then the fixes below follow if needed. The missing end is lost |
| Video over 2 GB | If you choose to split it, it is cut into parts first, then the fixes below follow for each part |
| Header at the end | Fix 1 moves it to the start. If that leaves it too big, Fix 2 and 3 follow |
| Header gives no video length (likely cause, not yet confirmed by a playback test) | Fix 1 writes the header again, with the length |
| Header exceeds the size limit | Fix 2 regroups the video data to reduce the header size |
| Header exceeds the limit after Fix 2 | Fix 3 also evens out the frame timing, moving no frame by more than 0.05 seconds. Supports H.264 or HEVC video with one AAC or Opus audio track |

Use `--30fps` only if these fixes fail. It re-encodes the video to 30 fps (29.97 for sources such as 59.94) as HEVC at about the same bitrate, so quality drops a little. Other video, audio and subtitle tracks are copied as they are. It runs even if the header is fine, but not on videos of 30 fps or lower.

The copy is saved next to the original (`sample_a_streamfix.mp4`, or `sample_a_30fps.mp4` with `--30fps`). Before saving, tg-streamfix checks that the header is small enough and at the start, and that no video, audio or subtitle track was lost or changed length. It also checks that you can still jump to as many points in the video as before. A `--30fps` copy gets new jump points instead, checked to be at most 2 seconds apart.

## Troubleshooting

| Message | What to do |
| --- | --- |
| `FFmpeg not found` | Run `winget install --id Gyan.FFmpeg`, then close the window and try again in a new one |
| `MP4Box not found` | Run `winget install --id GPAC.GPAC`, or install [GPAC](https://gpac.io) |
| `the following arguments are required: video` | Name a video in the command |
| `unrecognized arguments` | Put quotes around names with spaces. In a terminal, give one video at a time |
| `File not found` | Check the path |
| `No MP4 to fix in this folder` | Check that the MP4s are directly in the folder, not in a subfolder |
| `Unsupported file type` | Only `.mp4` files are handled |
| `Not a valid MP4, or the file is incomplete` | The header or nearly all the video is missing. Download the video again |
| `The file is incomplete: the last ... is missing` | The copy ends where the data did. If the download was cut off, download the video again and fix that. Parts of a split file are not joined |
| `No known issue found` | The header is not the problem. See Reports below |
| `Header position may not be the cause` | Try the fixed copy. If it won't play either, the cause is something else |
| `Check the audio sync near the end of the copy` | Play the end of the fixed copy and check that sound and picture match |
| `Data tracks left out` | Extras such as timecode were not copied. Video, audio and subtitles are unaffected |
| `Cannot rebuild safely` or `Could not fix without re-encoding` | If the video is over 2 GB, run again and choose to split it: each part gets a smaller header. Otherwise try `--30fps`, which only helps videos above 30 fps |
| `The fixed copy was rejected` | The copy failed a check and was not saved. If the video is above 30 fps, try `--30fps` if you haven't already |
| `GPU encoding not available` | Update the Nvidia driver, or add `--cpu` (very slow) |
| `already 30 fps or lower`, `no video track` or `bitrate of the video is unknown` | `--30fps` can't help with this video |
| `still too big at 30 fps` | tg-streamfix can't fix this video |
| `Cannot split` or `The parts were rejected` | The video could not be split safely, and no part was saved. With Telegram Premium, keep one file |
| `failed. Details are in the report` | FFmpeg or MP4Box stopped with an error. See Reports below |

## Reports

If a fix fails or no known issue is found, a report is saved next to the video, such as `sample_a_report.txt`, and its path is shown. It holds technical details about the video and the commands that were run. File names, folder paths and metadata tags are left out.

If you use Claude Code, the `debug-video` skill in this repo helps to find the cause from there.

## License

[MIT](LICENSE)
