"""Command-line demonstration for resumable HTTP downloads."""
from argparse import ArgumentParser
from pathlib import Path

from ..infra.downloader import RangeDownloader


def main():
    parser = ArgumentParser(description="HTTP Range + SHA256 断点续传演示")
    parser.add_argument("url")
    parser.add_argument("output", type=Path)
    parser.add_argument("--sha256", help="期望的 SHA256 十六进制摘要")
    args = parser.parse_args()

    last_percent = -1

    def progress(done, total):
        nonlocal last_percent
        percent = int(done * 100 / total) if total else -1
        if percent != last_percent:
            last_percent = percent
            print(f"\r已下载 {done} / {total or '未知'} 字节", end="", flush=True)

    result = RangeDownloader().download(
        args.url, args.output, expected_sha256=args.sha256, progress=progress,
    )
    print(f"\n下载完成：{result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
