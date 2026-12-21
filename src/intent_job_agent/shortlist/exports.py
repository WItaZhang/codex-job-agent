"""Regenerable local exports. Publish a complete file or leave the previous one intact."""

import csv
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TextIO

_COLUMNS = ("n", "job_id", "new", "wanted", "title", "company", "location", "url", "also", "why")


@contextmanager
def atomic_text(path: Path, encoding: str = "utf-8") -> Iterator[TextIO]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding=encoding, newline="", dir=path.parent, delete_on_close=False) as out:
        yield out
        out.close()
        Path(out.name).replace(path)


def _csv_cell(value) -> str:
    """Prevent untrusted posting text from running as a spreadsheet formula."""
    text = str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r", "\n") else text


def write_list(folder: Path, day: str, rate: str, items: list[dict], scope: dict) -> dict[str, str]:
    if scope:
        folder /= scope["selection_id"]
    json_path, csv_path = folder / f"{day}.json", folder / f"{day}.csv"
    doc = {"day": day, "agreement": rate, "jobs": items, **scope}
    # Stage both serializations before publishing either. A BOM lets Excel recognize Chinese.
    with atomic_text(json_path) as data, atomic_text(csv_path, "utf-8-sig") as table:
        json.dump(doc, data, ensure_ascii=False, indent=2)
        writer = csv.writer(table)
        writer.writerow(_COLUMNS)
        for item in items:
            row = {**item, "why": "；".join(item["why"]), "also": "；".join(item["also"])}
            writer.writerow([_csv_cell(row[column]) for column in _COLUMNS])
    return {"json": str(json_path), "csv": str(csv_path)}
