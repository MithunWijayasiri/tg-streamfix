# tg-streamfix

Python CLI. Finds why an MP4 won't stream in Telegram Desktop; fixes will follow. FFmpeg and MP4Box do the video work.

## Commands

```
pip install -e ".[dev]"
pytest
tg-streamfix sample_a.mp4
```

## Layout

- `src/tg_streamfix/boxes.py`: top-level MP4 box reader
- `src/tg_streamfix/detect.py`: ffprobe reading, decision rules, `HEADER_LIMIT`
- `src/tg_streamfix/cli.py`: arguments, terminal output
- `src/tg_streamfix/errors.py`: `StreamfixError`, message shown to user as is, exit code 1

## Rules

- Never change or overwrite the original video.
- Standard library only at runtime.
- Repo is public → dummy names such as `sample_a.mp4` in docs, tests, examples. Never commit videos or reports.
- Header position and size decide the fix. Don't guess from codec or frame rate.
- `HEADER_LIMIT` is 7 MiB: Telegram Desktop accepts a header when at most 1 MiB of what it reads on opening lies past the first 8 MiB of the file (`ComputeIsGoodHeader` in tdesktop `media_streaming_reader.cpp`). Largest header confirmed playing is 6.1 MB.
- Tests generate small files; never depend on real videos.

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
| `sample_c.mp4` | 15.0 MB, at end, uneven timestamps | Fix 3 (Fix 2 leaves 14.4 MB) |

`sample_c.mp4` has a small gap at each loop → Fix 3 shortens its video by 2.8 s. Not usable for judging audio sync.
