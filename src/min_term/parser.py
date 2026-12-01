"""Trích xuất câu SQL từ log dạng văn bản của PostgreSQL."""

import argparse
import re
from pathlib import Path


def latest_log() -> Path:
    result_dir = Path(__file__).resolve().parents[1] / "result"
    logs = (path for path in result_dir.glob("*/postgres.log") if path.is_file())
    latest = max(logs, key=lambda path: (path.stat().st_mtime_ns, path), default=None)
    if latest is None:
        raise FileNotFoundError(f"Không tìm thấy postgres.log trong {result_dir}")
    return latest


_HEADER = re.compile(r"^(?:\d{4}-\d{2}-\d{2} .*? \[(\d+)\] )?([A-Z]+):[ \t]*(.*)$", re.S)
_PARAM = re.compile(r"\$(\d+) = (NULL|'(?:[^']|'')*')(?:, |$)")


def read_session_executions(log_path: Path):
    """Ghép mỗi câu SQL với pid và chi tiết tham số từ cùng tiến trình PostgreSQL."""
    executions = []
    pending = {}

    def consume(lines):
        record = _HEADER.match("\n".join(lines))
        if record is None:
            return
        pid, level, message = record.groups()
        previous = pending.pop(pid, None)
        if level == "LOG":
            sql = re.match(r"(?:statement|execute [^:]+):\s*(.*)", message, re.S)
            if sql:
                params = {}
                executions.append((pid, sql[1].strip(), params))
                pending[pid] = params
        elif level == "DETAIL" and previous is not None and message.lower().startswith("parameters: "):
            detail = message[len("parameters: "):]
            pos = 0
            while pos < len(detail):
                match = _PARAM.match(detail, pos)
                if not match:
                    previous.clear()
                    break
                previous[match[1]] = match[2]
                pos = match.end()

    lines = []
    with log_path.open(encoding="utf-8") as stream:
        for line in stream:
            line = line.rstrip("\r\n")
            if line.startswith("\t"):
                lines.append(line[1:])
            else:
                if lines:
                    consume(lines)
                lines = [line]
    if lines:
        consume(lines)
    return executions


def read_executions(log_path: Path):
    """Ghép mỗi câu SQL với chi tiết tham số từ cùng tiến trình PostgreSQL."""
    return [(sql, params) for _, sql, params in read_session_executions(log_path)]


def parse_postgres_log(log_path: str | Path | None = None) -> list[str]:
    path = Path(log_path) if log_path is not None else latest_log()
    return [sql for sql, _ in read_executions(path)]


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "log_path",
        type=Path,
        nargs="?",
        help="Đường dẫn đến postgres.log (mặc định: log mới nhất trong src/result/)",
    )
    args = cli.parse_args()

    try:
        queries = parse_postgres_log(args.log_path)
    except (OSError, UnicodeError) as error:
        cli.exit(1, f"Không đọc được log PostgreSQL: {error}\n")

    for query in queries:
        print(query, end="\n\n")


if __name__ == "__main__":
    main()
