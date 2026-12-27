# tg-streamfix

Fixes MP4 videos that won't stream in Telegram Desktop and ask for a full download instead.

This usually happens because the video's header is at the end of the file or is too big. tg-streamfix will find the cause and write a fixed copy, without re-encoding whenever possible. Your original file is never changed.

> [!NOTE]
> Work in progress. For now it only tells you what is wrong with a video. It does not fix anything yet.

It will need Python, [FFmpeg](https://ffmpeg.org) and [GPAC (MP4Box)](https://gpac.io).

## License

[MIT](LICENSE)
