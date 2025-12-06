from dataclasses import dataclass


@dataclass
class SpiderConfig:
    base_url: str = "https://www.sc.gov.cn"
    list_path: str = "/10462/13241/list"
    start_page: int = 1
    end_page: int | None = None  # None 表示自动根据页面脚本解析最大页数
    request_timeout: int = 15
    sleep_between_requests: float = 1.0
    sleep_between_pages: float = 2.0
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0 Safari/537.36"
    )
    custom_rules: dict | None = None



