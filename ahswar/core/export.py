from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Iterator, Sequence

from .models import FileIndex


def _iter_export_batches(
    index: FileIndex,
    row_ids: Sequence[int],
    expected_ver: int,
    chunk_size: int = 4096,
) -> Iterator[list[tuple[str, str, str, bool, int, int]]]:
    total_rows = len(row_ids)
    for base in range(0, total_rows, chunk_size):
        end = min(total_rows, base + chunk_size)
        batch: list[tuple[str, str, str, bool, int, int]] = []
        with index.lock:
            if index.arena_version != expected_ver:
                break
            for row in range(base, end):
                iid = row_ids[row]
                if iid >= index.count or not index.is_active(iid):
                    continue
                is_d = index.is_dir(iid)
                sz = max(0, index.sizes[iid])
                mt = int(index.mtimes[iid])
                batch.append(
                    (
                        index.get_name(iid),
                        index.get_dir(iid),
                        index.full_path(iid),
                        is_d,
                        sz,
                        mt,
                    )
                )
        if batch:
            yield batch


def export_search_results(
    index: FileIndex,
    row_ids: Sequence[int],
    out_path: str | Path,
    arena_version: int | None = None,
) -> int:
    """Stream search results to CSV, EFU, or JSON without holding all rows in memory."""
    target = Path(out_path)
    ext = target.suffix.lower()
    expected_ver = index.arena_version if arena_version is None else arena_version
    written = 0

    if ext == ".json":
        with target.open("w", encoding="utf-8") as fp:
            fp.write("[\n")
            first = True
            for batch in _iter_export_batches(index, row_ids, expected_ver):
                for name, dir_path, full_path, is_d, sz, mt in batch:
                    rec = {
                        "name": name,
                        "path": dir_path,
                        "full_path": full_path,
                        "is_dir": is_d,
                        "size": None if is_d else sz,
                        "date_modified": mt,
                    }
                    fp.write(("  " if first else ",\n  ") + json.dumps(rec, ensure_ascii=False))
                    first = False
                    written += 1
            fp.write("\n]\n" if not first else "]\n")
        return written

    is_efu = ext == ".efu"
    with target.open("w", newline="", encoding="utf-8") as fp:
        writer = csv.writer(fp)
        if is_efu:
            writer.writerow(["Filename", "Size", "Date Modified", "Date Created", "Attributes"])
        else:
            writer.writerow(["Name", "Path", "Size", "Date Modified"])

        for batch in _iter_export_batches(index, row_ids, expected_ver):
            rows_out = [
                [full_path, "" if is_d else sz, mt, mt, 16 if is_d else 0]
                if is_efu
                else [name, dir_path, sz, mt]
                for name, dir_path, full_path, is_d, sz, mt in batch
            ]
            writer.writerows(rows_out)
            written += len(rows_out)
    return written
