from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

from .models import NewsItem


def save_to_txt_jsonl(items: Iterable[NewsItem], txt_path: str | Path) -> None:
    """导出为逐行 JSON 的 txt 文件。

    每行格式：
    {"url":"...","source":"...","title":"...","content":"..."}\\n
    """
    path = Path(txt_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open("w", encoding="utf-8") as f:
        for item in items:
            obj = {
                "url": item.url,
                "source": item.source,
                "title": item.title,
                "content": item.content,
            }
            line = json.dumps(obj, ensure_ascii=False)
            f.write(line + "\n")




