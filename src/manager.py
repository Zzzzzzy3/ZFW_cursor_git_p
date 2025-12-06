from __future__ import annotations

from pathlib import Path
from typing import Callable

from loguru import logger

from .config import SpiderConfig
from .models import NewsItem
from .spider import GenericRuleSpider, SichuanGovSpider
from .storage import save_to_csv
from .storage_txt import save_to_txt_jsonl


def run_spider(
    start_page: int = 1,
    end_page: int | None = None,
    output: str | Path = "data/sichuan_news.csv",
    progress_callback: Callable[[int], None] | None = None,
    result_callback: Callable[[list[NewsItem]], None] | None = None,
    base_url: str | None = None,
    list_path: str | None = None,
    custom_rules: dict | None = None,
) -> int:
    """爬虫管理入口：配置 + 启动 + 结果落盘。

    返回本次抓取的新闻数量，便于 CLI 或 Web 管理界面展示。
    """
    config = SpiderConfig(start_page=start_page, end_page=end_page, custom_rules=custom_rules)
    if base_url:
        config.base_url = base_url
    if list_path:
        config.list_path = list_path

    logger.add("logs/spider.log", rotation="1 MB", encoding="utf-8")
    logger.info("启动政府网站爬虫")
    if custom_rules:
        spider = GenericRuleSpider(config, custom_rules)
    else:
        spider = SichuanGovSpider(config)
    logger.info(f"起始页: {start_page}, 结束页: {end_page or '自动'}")

    items = []
    for idx, item in enumerate(spider.crawl(), start=1):
        items.append(item)
        if progress_callback is not None:
            progress_callback(idx)

    if result_callback is not None:
        try:
            result_callback(items)
        except Exception as exc:  # noqa: BLE001
            logger.error(f"result_callback 执行失败: {exc}")

    logger.info(f"本次共抓取到 {len(items)} 条新闻")
    if items:
        # CSV 导出
        try:
            save_to_csv(items, output)
            logger.info(f"CSV 结果已保存到: {output}")
        except Exception as exc:
            logger.error(f"CSV 保存失败: {exc}")

        # TXT(JSON 行) 导出，自动把 .csv 换成 .txt；如果没有后缀则加 .txt
        try:
            output_path = Path(output)
            if output_path.suffix.lower() == ".csv":
                txt_path = output_path.with_suffix(".txt")
            else:
                txt_path = output_path.with_suffix(output_path.suffix + ".txt")
            save_to_txt_jsonl(items, txt_path)
            logger.info(f"TXT(JSON 行) 结果已保存到: {txt_path}")
        except Exception as exc:
            logger.error(f"TXT 保存失败: {exc}")
    return len(items)


if __name__ == "__main__":
    # 默认从第 1 页开始，自动抓取到最后一页
    run_spider()


