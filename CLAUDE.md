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
- `HEADER_LIMIT` is 7 MiB: Telegram Desktop's header area is 8 MiB, largest header confirmed playing is 6.1 MB.
- Tests generate small files; never depend on real videos.
