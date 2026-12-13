"""Tính thời gian thực từ lần bắt đầu đầu tiên, kể cả khi chạy tiếp."""
from pathlib import Path
import sys
import time


def elapsed(directory):
    start = float((directory / "started-at").read_text())
    status = directory / "status.txt"
    stopped = status.exists() and any(marker in status.read_text() for marker in ("Hoàn tất ·", "Dừng do lỗi:"))
    end = status.stat().st_mtime if stopped else time.time()
    hours, remainder = divmod(max(0, int(end - start)), 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"Total time: {hours:02}:{minutes:02}:{seconds:02}"


def finish(directory):
    duration = elapsed(directory)
    report = directory / "report.md"
    if report.exists() and "Hoàn tất ·" in (directory / "status.txt").read_text():
        content = report.read_text().split("\nTotal time:")[0].rstrip()
        temp = report.with_suffix(".tmp")
        temp.write_text(f"{content}\n\n{duration}\n")
        temp.replace(report)
    print(duration, flush=True)


if __name__ == "__main__":
    root = Path(sys.argv[1])
    if "--finish" in sys.argv:
        finish(root)
    elif (root / "started-at").exists():
        print(elapsed(root))
