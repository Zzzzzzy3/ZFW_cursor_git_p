from __future__ import annotations

import csv
import json
from dataclasses import asdict
from pathlib import Path
from typing import Iterable

from .models import NewsItem


def save_to_csv(items: Iterable[NewsItem], csv_path: str | Path) -> None:
    path = Path(csv_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    fieldnames = ["url", "source", "title", "publish_date", "content"]
    write_header = not path.exists()

    with path.open("a", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        if write_header:
            writer.writeheader()
        for item in items:
            row = asdict(item)
            p_date = item.publish_date
            if hasattr(p_date, "strftime"):
                row["publish_date"] = p_date.strftime("%Y-%m-%d")
            else:
                row["publish_date"] = str(p_date or "")
            writer.writerow(row)


