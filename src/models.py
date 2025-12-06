from dataclasses import dataclass
from datetime import datetime


@dataclass
class NewsItem:
    url: str
    title: str
    publish_date: datetime | None
    content: str
    # 数据来源，例如：四川省人民政府网
    source: str = "四川省人民政府网"

