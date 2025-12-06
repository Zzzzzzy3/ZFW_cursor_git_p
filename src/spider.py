from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Generator, Iterable

import requests
from bs4 import BeautifulSoup
from loguru import logger
from lxml import etree

from .config import SpiderConfig
from .models import NewsItem

# 尝试导入Selenium相关模块
try:
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC
    SELENIUM_AVAILABLE = True
    # 尝试导入webdriver-manager（可选，用于自动管理ChromeDriver）
    try:
        from selenium.webdriver.chrome.service import Service
        from webdriver_manager.chrome import ChromeDriverManager
        WEBDRIVER_MANAGER_AVAILABLE = True
    except ImportError:
        WEBDRIVER_MANAGER_AVAILABLE = False
except ImportError:
    SELENIUM_AVAILABLE = False
    WEBDRIVER_MANAGER_AVAILABLE = False


DATE_PATTERN = re.compile(
    r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})(?:[日\sT]*(\d{1,2})[:时](\d{1,2}))?"
)


def _extract_datetime(text: str) -> str | None:
    match = DATE_PATTERN.search(text)
    if not match:
        return None
    year, month, day, hour, minute = match.groups()
    hour = hour or "00"
    minute = minute or "00"
    try:
        dt = datetime(int(year), int(month), int(day), int(hour), int(minute))
    except ValueError:
        return None
    return dt.strftime("%Y-%m-%d %H:%M:%S")


class BaseGovSpider:
    """基础政府站点爬虫：遍历列表页、请求详情页并产出新闻对象。"""

    def __init__(self, config: SpiderConfig | None = None) -> None:
        self.config = config or SpiderConfig()
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": self.config.user_agent})

    def crawl(self) -> Generator[NewsItem, None, None]:
        for list_url in self._iter_list_pages():
            logger.info(f"抓取列表页: {list_url}")
            html = self._get(list_url)
            if not html:
                continue
            soup = BeautifulSoup(html, "lxml")
            for detail_url, title, pub_str in self._parse_list_page(soup):
                logger.info(f"抓取详情: {title} ({detail_url})")
                detail_html = self._get(detail_url)
                if not detail_html:
                    continue
                detail_soup = BeautifulSoup(detail_html, "lxml")
                content = self._parse_detail_content(detail_soup)
                publish_date = self._parse_publish_date(pub_str, detail_soup) or ""
                yield NewsItem(
                    url=detail_url,
                    title=title.strip(),
                    publish_date=publish_date,
                    content=content.strip(),
                )
                time.sleep(self.config.sleep_between_requests)
            time.sleep(self.config.sleep_between_pages)

    # -------- 子类需实现的接口 --------
    def _iter_list_pages(self) -> Iterable[str]:  # pragma: no cover - abstract
        raise NotImplementedError

    def _parse_list_page(
        self, soup: BeautifulSoup
    ) -> Iterable[tuple[str, str, str | None]]:  # pragma: no cover - abstract
        raise NotImplementedError

    def _parse_detail_content(self, soup: BeautifulSoup) -> str:  # pragma: no cover
        raise NotImplementedError

    def _parse_publish_date(
        self, pub_str: str | None, detail_soup: BeautifulSoup
    ) -> str:  # pragma: no cover - abstract
        raise NotImplementedError

    # -------- 通用工具方法 --------
    def _get(self, url: str) -> str | None:
        try:
            resp = self.session.get(url, timeout=self.config.request_timeout)
            resp.raise_for_status()
            # 尝试多种编码方式
            if resp.encoding is None or resp.encoding.lower() in ['iso-8859-1', 'windows-1252']:
                resp.encoding = resp.apparent_encoding or 'utf-8'
            else:
                resp.encoding = resp.encoding
            return resp.text
        except Exception as exc:  # noqa: BLE001
            logger.error(f"请求失败: {url} - {exc}")
            return None
    
    def _get_with_selenium(self, url: str) -> str | None:
        """使用Selenium获取动态加载的页面内容"""
        if not SELENIUM_AVAILABLE:
            logger.warning("Selenium未安装，无法使用动态加载功能")
            logger.warning("请运行: pip install selenium")
            logger.warning("如果需要自动管理ChromeDriver，请运行: pip install webdriver-manager")
            return None
        
        driver = None
        try:
            chrome_options = Options()
            chrome_options.add_argument('--headless')
            chrome_options.add_argument('--no-sandbox')
            chrome_options.add_argument('--disable-dev-shm-usage')
            chrome_options.add_argument('--disable-gpu')
            chrome_options.add_argument('user-agent=' + self.config.user_agent)
            chrome_options.add_argument('--disable-blink-features=AutomationControlled')
            
            # 尝试使用webdriver-manager自动管理ChromeDriver
            if WEBDRIVER_MANAGER_AVAILABLE:
                try:
                    service = Service(ChromeDriverManager().install())
                    driver = webdriver.Chrome(service=service, options=chrome_options)
                    logger.info("使用webdriver-manager自动管理ChromeDriver")
                except Exception as e:
                    logger.warning(f"webdriver-manager失败，尝试直接使用ChromeDriver: {e}")
                    driver = webdriver.Chrome(options=chrome_options)
            else:
                driver = webdriver.Chrome(options=chrome_options)
            
            driver.set_page_load_timeout(30)
            
            logger.info(f"使用Selenium加载页面: {url}")
            driver.get(url)
            
            # 等待列表内容加载（等待包含日期的元素出现）
            try:
                WebDriverWait(driver, 15).until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, "span.date, div.news_box, div.list"))
                )
                logger.info("✓ 检测到列表内容已加载")
            except Exception as e:
                logger.warning(f"等待列表内容超时: {e}，继续获取HTML")
            
            # 等待一下确保内容加载完成
            time.sleep(3)
            
            html = driver.page_source
            logger.info(f"Selenium获取的HTML长度: {len(html)} 字符")
            
            driver.quit()
            return html
        except Exception as exc:  # noqa: BLE001
            logger.error(f"Selenium请求失败: {url} - {exc}")
            if driver:
                try:
                    driver.quit()
                except:
                    pass
            return None

    def _make_absolute(self, href: str) -> str:
        if href.startswith("http"):
            return href
        if href.startswith("//"):
            return f"https:{href}"
        if href.startswith("/"):
            return f"{self.config.base_url}{href}"
        return f"{self.config.base_url}/{href.lstrip('./')}"

    def _extract_date_from_detail(
        self, pub_str: str | None, detail_soup: BeautifulSoup
    ) -> str:
        candidates = []
        if pub_str:
            candidates.append(pub_str)
        detail_text = detail_soup.get_text(" ", strip=True)
        candidates.append(detail_text[:5000])  # 日期通常在前段文本里

        for text in candidates:
            if not text:
                continue
            dt = _extract_datetime(text)
            if dt:
                return dt
        return ""


class SichuanGovSpider(BaseGovSpider):
    """四川省政府网：保留原有的精细解析逻辑。"""

    def _iter_list_pages(self) -> Iterable[str]:
        base = f"{self.config.base_url}{self.config.list_path}"
        first_url = f"{base}.shtml"

        if self.config.end_page is None:
            html = self._get(first_url)
            max_page = 1
            if html:
                m = re.search(r"createPageHTML\([^,]+,\s*(\d+)", html)
                if m:
                    max_page = int(m.group(1))
            end_page = max_page
        else:
            end_page = self.config.end_page

        for page in range(self.config.start_page, end_page + 1):
            if page == 1:
                yield first_url
            else:
                yield f"{base}_{page}.shtml"

    def _parse_list_page(
        self, soup: BeautifulSoup
    ) -> Iterable[tuple[str, str, str | None]]:
        dash_table = soup.find(id="dash-table")
        if not dash_table:
            logger.warning("未找到 dash-table，尝试备选选择器")
            for li in soup.select("ul li a"):
                href = li.get("href")
                title = li.get("title") or li.get_text(strip=True)
                if not href or not title:
                    continue
                full_url = self._make_absolute(href)
                span = li.find_next("span")
                pub_str = span.get_text(strip=True) if span else None
                yield full_url, title, pub_str
            return

        for li in dash_table.find_all("li"):
            a = li.find("a")
            if not a:
                continue
            href = a.get("href")
            title = a.get("title") or a.get_text(strip=True)
            if not href or not title:
                continue
            full_url = self._make_absolute(href)
            span = li.find("span")
            pub_str = span.get_text(strip=True) if span else None
            yield full_url, title, pub_str

    def _parse_detail_content(self, soup: BeautifulSoup) -> str:
        container = soup.find(id="cmsArticleContent")
        if container:
            return self._clean_container(container)

        for selector in ["#content", "#zoom", ".article", "article", ".con"]:
            node = soup.select_one(selector)
            if node:
                return self._clean_container(node)

        body = soup.body
        if body:
            return self._clean_container(body)
        return ""

    def _clean_container(self, container: BeautifulSoup) -> str:
        ucap = container.find("ucapcontent")
        if ucap:
            container = ucap
        for tag in container.find_all(["script", "style", "noscript"]):
            tag.decompose()
        text = container.get_text(separator="\n", strip=True)
        lines = [line.strip() for line in text.split("\n") if line.strip()]
        return "\n".join(lines)

    def _parse_publish_date(self, pub_str: str | None, detail_soup: BeautifulSoup) -> str:
        return self._extract_date_from_detail(pub_str, detail_soup)


class GenericRuleSpider(BaseGovSpider):
    """通过自定义 CSS 规则支持更多政府站点。"""

    def __init__(self, config: SpiderConfig, rules: dict) -> None:
        super().__init__(config)
        self.rules = rules or {}

    def _iter_list_pages(self) -> Iterable[str]:
        first_page = (
            self.rules.get("first_page")
            or self.rules.get("start_url")
            or f"{self.config.base_url}{self.config.list_path}.shtml"
        )
        page_template = self.rules.get("page_template")
        max_page = self.config.end_page or self.rules.get("max_pages") or self.config.start_page

        for page in range(self.config.start_page, max_page + 1):
            if page == 1:
                yield first_page
            else:
                if not page_template:
                    break
                yield page_template.format(page=page)

    def _parse_list_page(
        self, soup: BeautifulSoup
    ) -> Iterable[tuple[str, str, str | None]]:
        selector = self.rules.get("list_selector")
        if not selector:
            logger.warning("自定义规则缺少 list_selector，跳过该列表页")
            return []

        items = soup.select(selector)
        if not items:
            logger.warning("list_selector 未匹配到内容：%s", selector)
            return []

        link_selector = self.rules.get("link_selector") or "a"
        link_attr = self.rules.get("link_attr") or "href"
        title_attr = self.rules.get("title_attr") or "title"
        date_selector = self.rules.get("date_selector")

        for item in items:
            a = item.select_one(link_selector) if link_selector else item
            if not a:
                continue
            href = a.get(link_attr)
            if not href:
                continue
            title = a.get(title_attr) or a.get_text(strip=True)
            if not title:
                continue
            pub_str = None
            if date_selector:
                date_el = item.select_one(date_selector)
                if date_el:
                    pub_str = date_el.get_text(strip=True)
            yield self._make_absolute(href), title, pub_str

    def _parse_detail_content(self, soup: BeautifulSoup) -> str:
        selectors = self.rules.get("detail_selector") or "#cmsArticleContent,#FontZoom,.article,article,.text"
        if isinstance(selectors, str):
            selector_list = [s.strip() for s in selectors.split(",")]
        else:
            selector_list = selectors

        for selector in selector_list:
            if not selector:
                continue
            container = soup.select_one(selector)
            if container:
                for tag in container.find_all(["script", "style", "noscript"]):
                    tag.decompose()
                text = container.get_text(separator="\n", strip=True)
                lines = [line.strip() for line in text.split("\n") if line.strip()]
                if lines:
                    return "\n".join(lines)
        return ""

    def _parse_publish_date(self, pub_str: str | None, detail_soup: BeautifulSoup) -> str:
        date_selector = self.rules.get("detail_date_selector")
        if date_selector:
            el = detail_soup.select_one(date_selector)
            if el:
                dt = _extract_datetime(el.get_text(" ", strip=True))
                if dt:
                    return dt
        return self._extract_date_from_detail(pub_str, detail_soup)


class PeopleDataSpider(BaseGovSpider):
    """人民数据政策解读爬虫：爬取每日最新的一篇政策解读。"""
    
    BASE_URL = "https://data.people.com.cn"
    LIST_URL = "https://data.people.com.cn/pd/gjzcxx"
    
    def __init__(self, config: SpiderConfig | None = None, target_date: str | None = None, days_ago: int = 0):
        """
        Args:
            config: 爬虫配置
            target_date: 目标日期，格式：YYYY-MM-DD，如果为None则使用当前日期
            days_ago: 往前推几天，0表示今天，1表示昨天，以此类推
        """
        super().__init__(config)
        self.target_date = target_date
        self.days_ago = days_ago
        
        # 计算目标日期
        if not self.target_date:
            from datetime import datetime, timedelta
            target_dt = datetime.now() - timedelta(days=days_ago)
            self.target_date = target_dt.strftime("%Y-%m-%d")
        
        logger.info(f"目标日期: {self.target_date}")
    
    def _iter_list_pages(self) -> Iterable[str]:
        """遍历列表页，只爬取第一页（最新内容）"""
        yield self.LIST_URL
    
    def _parse_list_page(
        self, soup: BeautifulSoup, for_single_crawl: bool = False
    ) -> Iterable[tuple[str, str, str | None]] | Iterable[tuple[str, str, str | None, bool]]:
        """
        解析列表页，返回最新的政策解读链接
        如果 for_single_crawl=True，返回 (url, title, date_str, should_stop)
        否则返回 (url, title, date_str)
        """
        # 使用lxml解析以支持XPath
        html = str(soup)
        tree = etree.HTML(html)
        
        # 查找所有政策解读条目
        items = []
        
        # 方法1：查找所有h2 > a链接（标题）
        # 根据搜索结果，列表页的结构是包含多个条目，每个条目有h2标题
        title_links = soup.find_all("h2")
        for h2 in title_links:
            a_tag = h2.find("a")
            if a_tag:
                href = a_tag.get("href", "").strip()
                title = a_tag.get_text(strip=True)
                
                if href and title and "解读" in title:
                    # 构建完整URL
                    if href.startswith("http"):
                        full_url = href
                    elif href.startswith("/"):
                        full_url = f"{self.BASE_URL}{href}"
                    else:
                        full_url = f"{self.BASE_URL}/{href}"
                    
                    # 查找日期（在同一区域）
                    date_str = None
                    # 尝试在父元素中查找日期
                    parent = h2.parent
                    if parent:
                        # 查找包含"日期"文本的元素
                        date_elements = parent.find_all(string=lambda text: text and re.match(r'\d{4}-\d{2}-\d{2}', text.strip()) if text else False)
                        if date_elements:
                            date_str = date_elements[0].strip()
                        else:
                            # 尝试查找包含日期的span或div
                            date_span = parent.find("span", string=re.compile(r'\d{4}-\d{2}-\d{2}'))
                            if not date_span:
                                date_span = parent.find("div", string=re.compile(r'\d{4}-\d{2}-\d{2}'))
                            if date_span:
                                date_str = date_span.get_text(strip=True)
                    
                    items.append((full_url, title, date_str))
        
        if not items:
            # 方法2：查找所有包含"解读"的链接
            all_links = soup.find_all("a", href=True)
            for link in all_links:
                href = link.get("href", "").strip()
                title = link.get_text(strip=True)
                if "解读" in title and href:
                    if href.startswith("http"):
                        full_url = href
                    elif href.startswith("/"):
                        full_url = f"{self.BASE_URL}{href}"
                    else:
                        full_url = f"{self.BASE_URL}/{href}"
                    items.append((full_url, title, None))
        
        if not items:
            logger.warning("未找到任何政策解读链接")
            return
        
        logger.info(f"找到 {len(items)} 个政策解读链接")
        
        # 如果只需要单篇爬取，返回第一个（最新的）
        if for_single_crawl:
            if items:
                url, title, date_str = items[0]
                logger.info(f"选择最新的文章: {title} ({date_str or '无日期'})")
                yield url, title, date_str, True
        else:
            # 返回所有文章
            for url, title, date_str in items:
                yield url, title, date_str
    
    def _parse_detail_content(self, soup: BeautifulSoup) -> str:
        """解析详情页内容，使用XPath定位"""
        # 使用lxml解析以支持XPath
        html = str(soup)
        tree = etree.HTML(html)
        
        # XPath: /html/body/div[3]/div[2]/div[1]/div/div[2]/div[1]/div/div/p/text()
        # 提取所有p标签的文本
        try:
            paragraphs = tree.xpath("/html/body/div[3]/div[2]/div[1]/div/div[2]/div[1]/div/div/p/text()")
            if paragraphs:
                # 合并所有段落文本
                content = "\n".join([p.strip() for p in paragraphs if p.strip()])
                if content:
                    logger.info(f"✓ 使用XPath提取内容，长度: {len(content)} 字符")
                    return content
        except Exception as e:
            logger.warning(f"XPath提取内容失败: {e}")
        
        # 备用方法：使用CSS选择器
        # 根据XPath结构，尝试找到对应的div
        # XPath: /html/body/div[3]/div[2]/div[1]/div/div[2]/div[1]/div/div
        # 转换为CSS选择器：body > div:nth-of-type(3) > div:nth-of-type(2) > div:nth-of-type(1) > div > div:nth-of-type(2) > div:nth-of-type(1) > div > div
        body = soup.body
        if body:
            divs = body.find_all("div", recursive=False)
            if len(divs) >= 3:
                target_div = divs[2]  # div[3] (索引从0开始)
                nested_divs = target_div.find_all("div", recursive=True)
                for div in nested_divs:
                    p_tags = div.find_all("p")
                    if len(p_tags) >= 3:  # 如果包含多个p标签，可能是内容区域
                        # 移除脚本和样式
                        for tag in div.find_all(["script", "style", "noscript"]):
                            tag.decompose()
                        text = div.get_text(separator="\n", strip=True)
                        lines = [line.strip() for line in text.split("\n") if line.strip()]
                        if lines and len("\n".join(lines)) > 100:  # 内容足够长
                            logger.info(f"✓ 使用备用方法提取内容，长度: {len('\n'.join(lines))} 字符")
                            return "\n".join(lines)
        
        # 最后备用：提取所有p标签
        all_p = soup.find_all("p")
        if all_p:
            paragraphs = []
            for p in all_p:
                text = p.get_text(strip=True)
                if text and len(text) > 10:  # 过滤太短的段落
                    paragraphs.append(text)
            if paragraphs:
                return "\n".join(paragraphs)
        
        return ""
    
    def _parse_publish_date(self, pub_str: str | None, detail_soup: BeautifulSoup) -> str:
        """解析发布日期"""
        if pub_str:
            dt = _extract_datetime(pub_str)
            if dt:
                return dt
        
        # 尝试从详情页提取日期
        html = str(detail_soup)
        tree = etree.HTML(html)
        
        # 查找包含日期的文本
        date_pattern = re.compile(r'\d{4}[-/年]\d{1,2}[-/月]\d{1,2}')
        all_text = detail_soup.get_text()
        matches = date_pattern.findall(all_text)
        if matches:
            dt = _extract_datetime(matches[0])
            if dt:
                return dt
        
        return pub_str or ""
    
    def crawl_single(self, timeout: int = 30) -> NewsItem | None:
        """
        爬取单篇文章（最新的政策解读）
        
        Args:
            timeout: 超时时间（秒），默认30秒
        """
        import time as time_module
        start_time = time_module.time()
        
        logger.info(f"开始爬取最新政策解读，超时时间: {timeout}秒")
        
        # 获取列表页
        list_url = self.LIST_URL
        logger.info(f"抓取列表页: {list_url}")
        
        html = self._get(list_url)
        if not html:
            logger.error("无法获取列表页内容")
            return None
        
        # 检查是否超时
        elapsed_time = time_module.time() - start_time
        if elapsed_time > timeout:
            logger.warning(f"爬取超时（{timeout}秒），已用时 {elapsed_time:.1f} 秒")
            return None
        
        soup = BeautifulSoup(html, "lxml")
        
        # 解析列表页，获取最新的文章链接
        found_article = False
        for detail_url, title, date_str, should_stop in self._parse_list_page(soup, for_single_crawl=True):
            if not detail_url or not title:
                continue
            
            found_article = True
            logger.info(f"找到文章: {title}")
            logger.info(f"详情页URL: {detail_url}")
            
            # 检查是否超时
            elapsed_time = time_module.time() - start_time
            if elapsed_time > timeout:
                logger.warning(f"爬取超时（{timeout}秒），已用时 {elapsed_time:.1f} 秒")
                return None
            
            # 获取详情页
            logger.info(f"抓取详情页: {detail_url}")
            detail_html = self._get(detail_url)
            if not detail_html:
                logger.warning(f"无法获取详情页内容: {detail_url}")
                continue
            
            # 检查是否超时
            elapsed_time = time_module.time() - start_time
            if elapsed_time > timeout:
                logger.warning(f"爬取超时（{timeout}秒），已用时 {elapsed_time:.1f} 秒")
                return None
            
            detail_soup = BeautifulSoup(detail_html, "lxml")
            
            # 提取标题（使用XPath）
            html = str(detail_soup)
            tree = etree.HTML(html)
            try:
                title_elements = tree.xpath("/html/body/div[3]/div[2]/div[1]/div/div[2]/div[1]/h2/a/text()")
                if title_elements:
                    title = title_elements[0].strip()
                    logger.info(f"✓ 使用XPath提取标题: {title}")
            except Exception as e:
                logger.warning(f"XPath提取标题失败: {e}，使用原标题")
            
            # 提取内容
            content = self._parse_detail_content(detail_soup)
            if not content:
                logger.warning("未能提取到内容")
                continue
            
            # 解析发布日期
            publish_date = self._parse_publish_date(date_str, detail_soup)
            
            # 转换日期字符串为datetime对象
            publish_dt = None
            if publish_date:
                try:
                    publish_dt = datetime.strptime(publish_date, "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    try:
                        publish_dt = datetime.strptime(publish_date, "%Y-%m-%d")
                    except ValueError:
                        pass
            
            # 创建NewsItem
            news_item = NewsItem(
                url=detail_url,
                title=title.strip(),
                publish_date=publish_dt,
                content=content.strip(),
            )
            
            logger.info(f"✓ 成功爬取文章: {title}")
            logger.info(f"  日期: {publish_date}")
            logger.info(f"  内容长度: {len(content)} 字符")
            
            return news_item
        
        if not found_article:
            logger.warning("未找到任何文章")
        
        return None


__all__ = ["SichuanGovSpider", "GenericRuleSpider", "BaseGovSpider", "PeopleDataSpider"]
