"""Xuất các mảnh ngang thành danh sách khối dữ liệu JSON cho BPG."""

import json
from collections.abc import Iterable, Iterator
from pathlib import Path
from tempfile import NamedTemporaryFile

try:
    from .com_min import observed_tables
    from .parser import latest_log
    from .phorizontal import fragment_predicate
except ImportError:
    from com_min import observed_tables
    from parser import latest_log
    from phorizontal import fragment_predicate


def create_datablock(min_terms: Iterable[str], table: str, start_id: int = 0) -> Iterator[dict]:
    """Tạo một khối cho mỗi điều kiện phân mảnh của bảng."""
    for block_id, predicate in enumerate(min_terms, start=start_id):
        yield {"block_id": block_id, "table": table, "predicate": predicate}


def export_datablocks(log: Path) -> tuple[Path, int]:
    """Ghi lần lượt các khối để không phải giữ toàn bộ chuỗi SQL trong bộ nhớ."""
    destination = log.with_name("datablock.json")
    count = 0
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=log.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write("[\n")
            for table, terms, selected, fragments in observed_tables(log):
                predicates = (fragment_predicate(terms, selected, sig) for sig in fragments)
                for block in create_datablock(predicates, table, start_id=count):
                    if count:
                        stream.write(",\n")
                    stream.write("  " + json.dumps(block, ensure_ascii=False))
                    count += 1
            stream.write("\n]\n")
            stream.close()
            temporary.replace(destination)
            destination.chmod(0o644)
        finally:
            temporary.unlink(missing_ok=True)
    return destination, count


if __name__ == "__main__":
    try:
        path, count = export_datablocks(latest_log())
        print(f"Đã lưu {count} khối dữ liệu vào {path}")
    except (OSError, ValueError) as error:
        raise SystemExit(str(error))
