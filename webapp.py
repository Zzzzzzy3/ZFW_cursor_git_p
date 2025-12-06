from __future__ import annotations

import json
import time
from pathlib import Path
from urllib.parse import urlparse
from threading import Lock, Thread
from typing import Callable, Optional

import flask
from flask import Flask, jsonify, redirect, render_template, request, url_for, flash
from werkzeug.utils import secure_filename
from flask_login import LoginManager, login_user, logout_user, login_required, current_user
from loguru import logger
import requests
from requests import HTTPError
from reportlab.pdfgen import canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.lib.pagesizes import A4
from io import BytesIO

from src.dify_client import DifyClient
from src.manager import run_spider
from src.models import NewsItem
from src.auth import User, UserManager
from src.spider import PeopleDataSpider
from src.config import SpiderConfig

app = Flask(__name__)
app.secret_key = "dev-secret-key-change-in-prod"  # Required for session management

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "login"

@login_manager.user_loader
def load_user(user_id):
    return User.get(user_id)

@app.template_filter("timestamp_to_date")
def timestamp_to_date(ts):
    if not ts:
        return ""
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
    except Exception:
        return str(ts)


DATA_DIR = Path("data")
TASK_FILE = DATA_DIR / "tasks.json"
EXEC_FILE = DATA_DIR / "executions.json"
KB_CONFIG_FILE = DATA_DIR / "dify_config.json"
SOURCE_FILE = DATA_DIR / "sources.json"
REPORTS_DIR = DATA_DIR / "reports"
DEFAULT_TXT_EXPORT = DATA_DIR / "sichuan_news.txt"

# Ensure reports directory exists
REPORTS_DIR.mkdir(parents=True, exist_ok=True)


def _load_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text("utf-8"))
    except Exception:  # noqa: BLE001
        return default


def _save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")


def load_kb_config() -> dict:
    default = {
        "base_url": "http://localhost/v1",
        "api_key": "dataset-alLUfEZxKrGSxO9DyLaoX4gC",
        "default_dataset_id": "",
        "default_document_id": "",
    }
    cfg = _load_json(KB_CONFIG_FILE, default)
    for key, value in default.items():
        cfg.setdefault(key, value)
    return cfg


kb_config = load_kb_config()
kb_config = load_kb_config()
kb_client = DifyClient(kb_config["base_url"], kb_config["api_key"])

# 专门用于工作流的客户端 (使用 workflow api key)
WORKFLOW_API_KEY = "app-eonSsbQ7em9Nh7ym3w3VVXd5"
workflow_client = DifyClient(kb_config["base_url"], WORKFLOW_API_KEY)

# 会议政策工作流客户端 (用于会议政策大屏)
CONFERENCE_WORKFLOW_API_KEY = "app-mhaXBJQb7QRGUsuT2GsMcpR1"
CONFERENCE_WORKFLOW_BASE_URL = "http://localhost/v1"
conference_workflow_client = DifyClient(CONFERENCE_WORKFLOW_BASE_URL, CONFERENCE_WORKFLOW_API_KEY)

# 政策解读工作流客户端 (用于今日政策解读)
POLICY_INTERPRETATION_API_KEY = "app-yG5FRuolWbYXHOFzKnet0Gsk"
POLICY_INTERPRETATION_BASE_URL = "http://localhost/v1"
policy_interpretation_client = DifyClient(POLICY_INTERPRETATION_BASE_URL, POLICY_INTERPRETATION_API_KEY)

# 群众焦点工作流客户端 (用于群众焦点分析)
PUBLIC_FOCUS_WORKFLOW_API_KEY = "app-1rVj8aWxvjNz6WJV5D7K9Bqh"
PUBLIC_FOCUS_WORKFLOW_BASE_URL = "http://localhost/v1"
public_focus_workflow_client = DifyClient(PUBLIC_FOCUS_WORKFLOW_BASE_URL, PUBLIC_FOCUS_WORKFLOW_API_KEY)

# 向群众解读工作流客户端
PUBLIC_INTERPRETATION_WORKFLOW_API_KEY = "app-q6kaZfodGtMLI9bcPy9mOCPR"
PUBLIC_INTERPRETATION_WORKFLOW_BASE_URL = "http://localhost/v1"
public_interpretation_workflow_client = DifyClient(PUBLIC_INTERPRETATION_WORKFLOW_BASE_URL, PUBLIC_INTERPRETATION_WORKFLOW_API_KEY)

# 硅基流动AI配置（用于领域政策解读）
SILICONFLOW_API_KEY = "sk-efcvcbthhykuvztrhzxmfajqfltqngqjexhbssrpvyzygxsa"
SILICONFLOW_API_URL = "https://api.siliconflow.cn/v1/chat/completions"
SILICONFLOW_MODEL = "deepseek-ai/DeepSeek-V3.1-Terminus"


# 会议数据存储
conference_data = {
    "conferences": {},  # {地点: [会议名称列表]}
    "total_count": 0,
    "monthly_new": 0,
    "regions_count": 0,
    "last_updated": None
}

# 群众焦点数据存储
public_focus_data = {
    "summary": "",
    "chart_data": [],
    "last_updated": None
}


def save_kb_config() -> None:
    _save_json(KB_CONFIG_FILE, kb_config)


def kb_action(func: Callable[[], Optional[dict]]):
    try:
        result = func()
        return jsonify({"success": True, "data": result or {}})
    except HTTPError as exc:
        status = exc.response.status_code
        detail = exc.response.text or str(exc)
        return jsonify({"success": False, "error": detail}), status
    except Exception as exc:  # noqa: BLE001
        return jsonify({"success": False, "error": str(exc)}), 500


def ingest_news_items(task_name: str, items: list[NewsItem], target_dataset_id: str = "") -> str:
    """将爬取的新闻项导入到 Dify 知识库。
    
    每个新闻项创建一个独立的文档，每个文档包含一个 JSON 对象：
    {"url": "...", "source": "...", "title": "...", "content": "..."}
    确保每个文档对应一个完整的新闻项，不会混乱。
    """
    if not items:
        return "无可导入内容，已跳过。"

    # 创建或使用现有知识库
    if target_dataset_id:
        dataset_id = target_dataset_id
        # 使用任务名+时间作为文档名的前缀，避免 dataset_name 未定义
        dataset_name = f"{task_name}-{time.strftime('%Y%m%d-%H%M%S')}"
    else:
        dataset_name = f"{task_name}-{time.strftime('%Y%m%d-%H%M%S')}"
        description = f"自动导入：{len(items)} 条新闻"
        dataset_resp = kb_client.create_dataset(dataset_name, description)
        dataset_obj = dataset_resp.get("dataset") or dataset_resp
        dataset_id = dataset_obj.get("id")
        if not dataset_id:
            raise ValueError("创建知识库失败，未返回 ID")
            
    kb_config["default_dataset_id"] = dataset_id
    kb_config["default_document_id"] = ""
    save_kb_config()

    # 创建一个空文档作为容器，然后为每个新闻项创建文档块
    # 使用文档块 API 可以确保每个块不会被自动分段
    doc_name = f"{dataset_name}-文档"
    # 创建空文档，避免初始内容干扰
    doc_text = ""  # 空文档，避免自动分段
    doc_resp = kb_client.create_document_by_text(
        dataset_id, 
        doc_name, 
        doc_text,
        process_mode="automatic",
        doc_language="中文"
    )
    document_obj = doc_resp.get("document") or doc_resp
    document_id = document_obj.get("id")
    if not document_id:
        raise ValueError("创建文档失败，未返回 ID")
    
    kb_config["default_document_id"] = document_id
    save_kb_config()

    # 等待文档创建完成（短暂延迟，确保文档已就绪）
    time.sleep(1)

    # 为每个新闻项创建一个文档块（segment）
    # 每个块包含一个完整的 JSON 对象，不会被自动分段
    success_count = 0
    error_count = 0
    
    for idx, item in enumerate(items, start=1):
        try:
            # 构建 JSON 对象
            data = {
                "url": item.url,
                "source": item.source,
                "title": item.title,
                "content": item.content,
            }
            # 将 JSON 对象转换为字符串，作为文档块的内容
            # 使用文档块 API 创建，确保整个 JSON 作为一个完整块，不会被分段
            block_text = json.dumps(data, ensure_ascii=False, indent=None)
            
            # 验证 block_text 不为空
            if not block_text or len(block_text.strip()) == 0:
                logger.warning(f"第 {idx} 条新闻的 JSON 内容为空，跳过")
                error_count += 1
                continue
            
            # 创建文档块，整个 JSON 对象作为一个完整的块
            resp = kb_client.create_segment(dataset_id, document_id, block_text)
            # 验证响应
            if resp:
                success_count += 1
                logger.debug(f"成功创建文档块 {idx}/{len(items)}: {item.title[:30] if item.title else '无标题'}")
            else:
                error_count += 1
                logger.warning(f"创建文档块返回空响应（第 {idx} 条）")
            
            # 每 10 个块稍作延迟，避免请求过快
            if idx % 10 == 0:
                time.sleep(0.5)
            else:
                time.sleep(0.1)  # 每个块之间也稍作延迟
                
        except Exception as exc:  # noqa: BLE001
            error_count += 1
            logger.error(f"创建文档块失败（第 {idx} 条）: {exc}", exc_info=True)
            continue

    result_msg = f"已创建知识库 {dataset_id}，文档 {document_id}，成功导入 {success_count} 个文档块"
    if error_count > 0:
        result_msg += f"，失败 {error_count} 个"
    return result_msg


class TaskStore:
    """简单的 JSON 文件任务存储."""

    @staticmethod
    def list_tasks():
        return _load_json(TASK_FILE, [])

    @staticmethod
    def save_tasks(tasks):
        _save_json(TASK_FILE, tasks)

    @staticmethod
    def upsert_task(task):
        tasks = TaskStore.list_tasks()
        if "id" in task and task["id"] is not None:
            tasks = [t for t in tasks if t["id"] != task["id"]]
        else:
            task["id"] = int(time.time() * 1000)
        tasks.append(task)
        TaskStore.save_tasks(tasks)

    @staticmethod
    def delete_task(task_id: int):
        tasks = TaskStore.list_tasks()
        tasks = [t for t in tasks if t["id"] != task_id]
        TaskStore.save_tasks(tasks)

    @staticmethod
    def get_task(task_id: int):
        for t in TaskStore.list_tasks():
            if t["id"] == task_id:
                return t
        return None


class ExecutionStore:
    @staticmethod
    def list_executions(limit: int = 5):
        data = _load_json(EXEC_FILE, [])
        data.sort(key=lambda x: x.get("start_time", ""), reverse=True)
        return data[:limit]

    @staticmethod
    def add_execution(record):
        data = _load_json(EXEC_FILE, [])
        data.append(record)
        _save_json(EXEC_FILE, data)

    @staticmethod
    def get_last_run_ts(task_id: int) -> float | None:
        """获取某个任务最近一次执行的时间戳（秒）。"""
        data = _load_json(EXEC_FILE, [])
        last_ts: float | None = None
        for rec in data:
            if rec.get("task_id") != task_id:
                continue
            ts_str = rec.get("start_time") or ""
            if not ts_str:
                continue
            try:
                # 统一按 "%Y-%m-%d %H:%M:%S" 解析
                t = time.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
                ts = time.mktime(t)
                if last_ts is None or ts > last_ts:
                    last_ts = ts
            except Exception:
                continue
        return last_ts


def add_source_from_task(task: dict) -> None:
    """根据成功的任务，将其 URL 和名称记录为新的预置数据源."""
    global CRAWL_SOURCES
    url = (task.get("target_url") or "").strip()
    name = (task.get("name") or "").strip()
    if not url:
        return
    rules = extract_custom_rules(task)
    # 已存在相同 URL 则不重复添加，只更新名称
    updated = False
    for item in CRAWL_SOURCES:
        if (item.get("url") or "").strip() == url:
            if name:
                item["name"] = name
            if rules:
                item["rules"] = rules
            updated = True
            break
    if not updated:
        CRAWL_SOURCES.append(
            {
                "id": str(int(time.time() * 1000)),
                "name": name or url,
                "url": url,
                "rules": rules,
            }
        )
    save_sources(CRAWL_SOURCES)


class SpiderState:
    def __init__(self) -> None:
        self._lock = Lock()
        self.running: bool = False
        self.current_task_id: Optional[int] = None
        self.current_task_name: str = ""
        self.current_count: int = 0
        self.last_message: str = ""

    def to_dict(self) -> dict:
        with self._lock:
            return {
                "running": self.running,
                "current_task_id": self.current_task_id,
                "current_task_name": self.current_task_name,
                "current_count": self.current_count,
                "last_message": self.last_message,
            }

    def start(self, task: dict) -> None:
        with self._lock:
            if self.running:
                return
            self.running = True
            self.current_task_id = task["id"]
            self.current_task_name = task["name"]
            self.current_count = 0
            self.last_message = "任务已启动..."

        def _task() -> None:
            start_ts = time.strftime("%Y-%m-%d %H:%M:%S")
            record = {
                "task_id": task["id"],
                "task_name": task["name"],
                "start_time": start_ts,
                "end_time": "",
                "count": 0,
                "status": "running",
                "message": "",
            }

            try:
                out_path = Path(task.get("output_path") or "data/sichuan_news.csv")
                out_path.parent.mkdir(parents=True, exist_ok=True)

                # 可选：根据任务配置的 target_url 动态解析数据源
                base_url: str | None = None
                list_path: str | None = None
                target_url = (task.get("target_url") or "").strip()
                if target_url:
                    try:
                        parsed = urlparse(target_url)
                        if parsed.scheme and parsed.netloc and parsed.path:
                            base_url = f"{parsed.scheme}://{parsed.netloc}"
                            # 去掉末尾 .shtml 等后缀，只保留前缀用于分页，如 /10462/13241/list
                            path = parsed.path
                            if "." in path:
                                path = path.rsplit(".", 1)[0]
                            list_path = path
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(f"解析 target_url 失败，将使用默认配置: {exc}")

                def progress(n: int) -> None:
                    with self._lock:
                        self.current_count = n
                        self.last_message = f"正在抓取：第 {n} 条..."

                import_message = ""

                def on_result(items: list[NewsItem]) -> None:
                    nonlocal import_message
                    try:
                        # 传入任务配置的 dataset_id
                        target_ds_id = task.get("dataset_id", "")
                        import_message = ingest_news_items(task["name"], items, target_ds_id)
                    except Exception as exc:  # noqa: BLE001
                        import_message = f"导入知识库失败：{exc}"

                custom_rules = extract_custom_rules(task)
                if not custom_rules and target_url:
                    preset_rules = find_source_rules(target_url)
                    if preset_rules:
                        custom_rules = preset_rules
                count = run_spider(
                    start_page=int(task.get("start_page") or 1),
                    end_page=int(task["end_page"])
                    if str(task.get("end_page", "")).strip()
                    else None,
                    output=str(out_path),
                    progress_callback=progress,
                    result_callback=on_result,
                    base_url=base_url,
                    list_path=list_path,
                    custom_rules=custom_rules,
                )
                record["count"] = count
                record["status"] = "success"
                msg = f"抓取 {count} 条，输出：{out_path}"
                if import_message:
                    msg += f"；{import_message}"
                record["message"] = msg
                # 成功抓取且有目标 URL 时，自动把该任务保存为预置数据源
                if count > 0 and (task.get("target_url") or "").strip():
                    try:
                        add_source_from_task(task)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(f"保存预置数据源失败：{exc}")
            except Exception as exc:  # noqa: BLE001
                record["status"] = "failed"
                record["message"] = str(exc)
            finally:
                record["end_time"] = time.strftime("%Y-%m-%d %H:%M:%S")
                ExecutionStore.add_execution(record)
                with self._lock:
                    self.running = False
                    self.last_message = (
                        "任务完成。" if record["status"] == "success" else "任务失败。"
                    )

        Thread(target=_task, daemon=True).start()


state = SpiderState()


def load_sources() -> list[dict]:
    """加载爬取目标（预置数据源）列表."""
    default_sources: list[dict] = [
        {
            "id": "sc_gov_main",
            "name": "四川省政府网 - 政务要闻",
            "url": "https://www.sc.gov.cn/10462/13241/list.shtml",
        },
        {
            "id": "cq_gov_regs",
            "name": "重庆市司法局 - 政府规章库",
            "url": "https://sfj.cq.gov.cn/xzwjk/page/shizhengfu/guizhangku/index.html",
            "rules": {
                "first_page": "https://sfj.cq.gov.cn/xzwjk/page/shizhengfu/guizhangku/index.html",
                "page_template": "https://sfj.cq.gov.cn/xzwjk/page/shizhengfu/guizhangku/index_{page}.html",
                "list_selector": ".list li",
                "link_selector": "a",
                "date_selector": "span",
                "detail_selector": "#zoom,.article,.article-content",
                "detail_date_selector": ".time,.date",
                "max_pages": 20,
            },
        },
        {
            "id": "yn_gov_policy",
            "name": "云南省政府网 - 政策解读",
            "url": "https://www.yn.gov.cn/zwgk/zcjd/index.html",
            "rules": {
                "first_page": "https://www.yn.gov.cn/zwgk/zcjd/index.html",
                "page_template": "https://www.yn.gov.cn/zwgk/zcjd/index_{page}.html",
                "list_selector": ".zwgk-lists li",
                "link_selector": "a",
                "date_selector": "span",
                "detail_selector": "#content,.article,.article-con",
                "detail_date_selector": ".time,.date",
                "max_pages": 15,
            },
        },
        {
            "id": "gov_cn_policy",
            "name": "中国政府网 - 政策文件",
            "url": "https://www.gov.cn/zhengce/index.htm",
            "rules": {
                "first_page": "https://www.gov.cn/zhengce/index.htm",
                "page_template": "https://www.gov.cn/zhengce/index_{page}.htm",
                "list_selector": ".news_box li",
                "link_selector": "a",
                "date_selector": "span",
                "detail_selector": "#UCAP-CONTENT,.article,.pages_content",
                "detail_date_selector": ".pages-date,.date",
                "max_pages": 10,
            },
        },
        {
            "id": "cq_gov_jrcq",
            "name": "重庆市政府网 - 今日重庆",
            "url": "https://www.cq.gov.cn/ywdt/jrcq/index_1.html",
            "rules": {
                "first_page": "https://www.cq.gov.cn/ywdt/jrcq/index_1.html",
                "page_template": "https://www.cq.gov.cn/ywdt/jrcq/index_{page}.html",
                "list_selector": ".list li, .list1 li",
                "link_selector": "a",
                "date_selector": "span",
                "detail_selector": "#zoom,.article,.article-content,.pages_content",
                "detail_date_selector": ".pages-date,.time,.date",
                "max_pages": 30,
            },
        },
    ]

    stored = _load_json(SOURCE_FILE, [])
    if not isinstance(stored, list):
        stored = []

    merged = default_sources + stored
    seen: dict[str, dict] = {}
    for item in merged:
        url = (item.get("url") or "").strip()
        name = (item.get("name") or "").strip() or url
        if not url:
            continue
        seen[url] = {
            "id": item.get("id") or str(len(seen) + 1),
            "name": name,
            "url": url,
            "rules": item.get("rules"),
        }
    return list(seen.values())


def save_sources(sources: list[dict]) -> None:
    _save_json(SOURCE_FILE, sources)


CRAWL_SOURCES = load_sources()


def find_source_rules(target_url: str) -> dict | None:
    """根据 URL 在预置数据源中查找规则."""
    if not target_url:
        return None
    normalized = target_url.rstrip("/")
    for src in CRAWL_SOURCES:
        url = (src.get("url") or "").rstrip("/")
        if url and url == normalized and src.get("rules"):
            return src["rules"]
    return None


def extract_custom_rules(task: dict) -> dict | None:
    """尝试从任务的 rule_text 中解析自定义 CSS 规则。"""
    if (task.get("rule_type") or "").lower() != "css":
        return None
    text = (task.get("rule_text") or "").strip()
    if not text:
        return None
    try:
        rules = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(rules, dict):
        return None
    if not rules.get("list_selector"):
        return None
    if "first_page" not in rules and task.get("target_url"):
        rules["first_page"] = task["target_url"]
    return rules


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("index"))
    
    if request.method == "POST":
        username = request.form.get("username")
        password = request.form.get("password")
        user = UserManager.verify_user(username, password)
        if user:
            login_user(user)
            return redirect(url_for("index"))
        else:
            flash("用户名或密码错误")
    
    return render_template("login.html")

@app.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("index"))
        
    if request.method == "POST":
        username = request.form.get("username")
        password = request.form.get("password")
        confirm = request.form.get("confirm_password")
        
        if password != confirm:
            flash("两次输入的密码不一致")
        elif UserManager.create_user(username, password):
            flash("注册成功，请登录")
            return redirect(url_for("login"))
        else:
            flash("用户名已存在")
            
    return render_template("register.html")

@app.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("login"))

@app.route("/profile")
@login_required
def profile():
    all_users = UserManager.list_all_users()
    return render_template("profile.html", user=current_user, all_users=all_users)

@app.route("/api/users", methods=["GET"])
@login_required
def get_all_users():
    """获取所有用户列表"""
    users = UserManager.list_all_users()
    return jsonify({"success": True, "data": users})

@app.route("/api/users/<user_id>", methods=["DELETE"])
@login_required
def delete_user(user_id):
    """删除指定用户"""
    # 防止删除当前登录用户
    if str(user_id) == str(current_user.id):
        return jsonify({"success": False, "error": "不能删除当前登录用户"}), 400
    
    if UserManager.delete_user(user_id):
        return jsonify({"success": True})
    else:
        return jsonify({"success": False, "error": "用户不存在"}), 404

@app.route("/", methods=["GET"])
@login_required
def index() -> str:
    tasks = TaskStore.list_tasks()
    # 按 ID (时间) 倒序排列并只取前 5 条
    tasks.sort(key=lambda x: x.get("id", 0), reverse=True)
    tasks = tasks[:5]
    executions = ExecutionStore.list_executions()
    status = state.to_dict()
    return render_template(
        "index.html", tasks=tasks, executions=executions, status=status
    )


@app.route("/task", methods=["GET"])
@login_required
def task_page() -> str:
    tasks = TaskStore.list_tasks()
    # 按 ID (时间) 倒序排列并只取前 5 条
    tasks.sort(key=lambda x: x.get("id", 0), reverse=True)
    tasks = tasks[:5]
    executions = ExecutionStore.list_executions()
    status = state.to_dict()
    
    # 获取现有知识库列表供选择
    datasets = []
    try:
        resp = kb_client.list_datasets()
        datasets = resp.get("data", [])
    except Exception as e:
        logger.warning(f"获取知识库列表失败: {e}")

    return render_template(
        "task.html",
        tasks=tasks,
        executions=executions,
        status=status,
        sources=CRAWL_SOURCES,
        datasets=datasets,
    )


# ==================== 向群众解读模块 ====================

@app.route("/public-interpretation", methods=["GET"])
@login_required
def public_interpretation_page():
    """向群众解读页面"""
    return render_template("public_interpretation.html")


@app.route("/api/public-interpretation/process", methods=["POST"])
@login_required
def public_interpretation_process():
    """处理文件并调用Dify工作流 - 仅支持txt和pdf文件"""
    try:
        # 检查文件
        if 'files' not in request.files:
            return jsonify({"success": False, "error": "未上传文件"}), 400
        
        files = request.files.getlist('files')
        if not files or len(files) == 0:
            return jsonify({"success": False, "error": "未选择文件"}), 400
        
        # 只支持txt和pdf
        allowed_extensions = {'.txt', '.pdf'}
        max_size = 10 * 1024 * 1024  # 10MB
        
        # 提取文本内容
        extracted_texts = []
        
        for file in files:
            if file.filename == '':
                continue
            
            original_filename = file.filename
            filename = secure_filename(original_filename)
            
            # 提取扩展名
            file_ext = ''
            if '.' in original_filename:
                parts = original_filename.rsplit('.', 1)
                if len(parts) == 2:
                    file_ext = '.' + parts[1].lower().strip()
            
            if not file_ext and '.' in filename:
                parts = filename.rsplit('.', 1)
                if len(parts) == 2:
                    file_ext = '.' + parts[1].lower().strip()
            
            logger.info(f"处理文件: {original_filename}, 扩展名: {file_ext}")
            
            # 验证文件格式
            if not file_ext or file_ext not in allowed_extensions:
                return jsonify({
                    "success": False,
                    "error": f"文件 {original_filename} 格式不支持，仅支持 .txt 和 .pdf 格式"
                }), 400
            
            # 验证文件大小
            file.seek(0, 2)
            file_size = file.tell()
            file.seek(0)
            
            if file_size > max_size:
                return jsonify({
                    "success": False,
                    "error": f"文件 {filename} 超过 10MB 大小限制"
                }), 400
            
            # 提取文本内容
            try:
                if file_ext == '.txt':
                    # 读取txt文件
                    file_content = file.read()
                    # 尝试多种编码
                    text = None
                    for encoding in ['utf-8', 'gbk', 'gb2312', 'latin-1']:
                        try:
                            text = file_content.decode(encoding)
                            break
                        except UnicodeDecodeError:
                            continue
                    
                    if text is None:
                        return jsonify({
                            "success": False,
                            "error": f"文件 {filename} 无法解码，请确保文件使用UTF-8、GBK或GB2312编码"
                        }), 400
                    
                    extracted_texts.append(text.strip())
                    logger.info(f"从TXT文件提取文本，长度: {len(text)} 字符")
                
                elif file_ext == '.pdf':
                    # 提取PDF文本 - 优先使用PyMuPDF，备选pypdf
                    pdf_library = None
                    use_pypdf = False
                    
                    # 尝试导入PyMuPDF (推荐)
                    import sys
                    logger.info(f"开始导入PDF处理库，Python环境: {sys.executable}")
                    try:
                        import fitz  # PyMuPDF
                        pdf_library = fitz
                        logger.info("成功导入PyMuPDF (fitz)，使用PyMuPDF处理PDF文件")
                    except ImportError as e1:
                        logger.warning(f"导入fitz失败: {e1}，尝试导入pymupdf")
                        try:
                            import pymupdf as fitz  # PyMuPDF的新版本
                            pdf_library = fitz
                            logger.info("成功导入pymupdf，使用PyMuPDF处理PDF文件")
                        except ImportError as e2:
                            logger.warning(f"导入pymupdf失败: {e2}，尝试使用pypdf")
                            try:
                                from pypdf import PdfReader
                                pdf_library = PdfReader
                                use_pypdf = True
                                logger.info("成功导入pypdf，使用pypdf处理PDF文件")
                            except ImportError as e3:
                                logger.error(f"所有PDF处理库导入失败。fitz: {e1}, pymupdf: {e2}, pypdf: {e3}")
                                logger.error(f"Python环境: {sys.executable}")
                                return jsonify({
                                    "success": False,
                                    "error": f"PDF处理需要安装PyMuPDF或pypdf库。\n请运行以下命令之一：\n1. pip install pymupdf (推荐)\n2. pip install pypdf\n\n当前Python环境: {sys.executable}\n\n详细错误: fitz={str(e1)}, pymupdf={str(e2)}, pypdf={str(e3)}"
                                }), 500
                    
                    try:
                        file_content = file.read()
                        
                        if not use_pypdf and pdf_library is not None:
                            # 使用PyMuPDF处理
                            pdf_doc = pdf_library.open(stream=file_content, filetype="pdf")
                            text_parts = []
                            
                            for page_num in range(len(pdf_doc)):
                                page = pdf_doc[page_num]
                                text_parts.append(page.get_text())
                            
                            pdf_doc.close()
                            text = "\n".join(text_parts).strip()
                        elif use_pypdf and pdf_library is not None:
                            # 使用pypdf处理
                            from io import BytesIO
                            pdf_file = BytesIO(file_content)
                            pdf_reader = pdf_library(pdf_file)
                            text_parts = []
                            
                            for page in pdf_reader.pages:
                                text_parts.append(page.extract_text())
                            
                            text = "\n".join(text_parts).strip()
                        else:
                            return jsonify({
                                "success": False,
                                "error": "PDF处理库初始化失败"
                            }), 500
                        
                        if not text:
                            return jsonify({
                                "success": False,
                                "error": f"文件 {filename} 是PDF格式，但无法提取文本内容（可能是扫描版PDF或加密PDF）"
                            }), 400
                        
                        extracted_texts.append(text)
                        logger.info(f"从PDF文件提取文本，长度: {len(text)} 字符")
                    except Exception as pdf_error:
                        logger.error(f"PDF处理失败: {pdf_error}", exc_info=True)
                        error_msg = str(pdf_error)
                        # 提供更友好的错误信息
                        if "encrypted" in error_msg.lower() or "password" in error_msg.lower():
                            return jsonify({
                                "success": False,
                                "error": f"PDF文件 {filename} 已加密，无法提取文本内容。请先解密PDF文件。"
                            }), 400
                        elif "corrupt" in error_msg.lower() or "damaged" in error_msg.lower():
                            return jsonify({
                                "success": False,
                                "error": f"PDF文件 {filename} 可能已损坏，无法读取。请检查文件完整性。"
                            }), 400
                        else:
                            return jsonify({
                                "success": False,
                                "error": f"PDF文件处理失败: {error_msg}。请确保PDF文件未损坏且包含可提取的文本内容。"
                            }), 500
                
            except Exception as e:
                logger.error(f"提取文件 {filename} 文本失败: {e}", exc_info=True)
                return jsonify({
                    "success": False,
                    "error": f"提取文件 {filename} 文本失败: {str(e)}"
                }), 500
        
        if len(extracted_texts) == 0:
            return jsonify({"success": False, "error": "没有成功提取文本内容"}), 400
        
        # 合并所有文本（如果有多个文件）
        combined_text = "\n\n".join(extracted_texts)
        logger.info(f"提取的总文本长度: {len(combined_text)} 字符")
        
        if not combined_text.strip():
            return jsonify({
                "success": False,
                "error": "提取的文本内容为空"
            }), 400
        
        # 限制文本长度为255个字符
        if len(combined_text) > 255:
            combined_text = combined_text[:255]
            logger.info(f"文本已截取到255个字符")
        
        # 调用Dify工作流
        # 按照Dify API文档：POST /v1/workflows/run
        # inputs中的key对应工作流的输入变量名
        user_id = f"public-interpretation-user-{current_user.username if hasattr(current_user, 'username') else '001'}"
        
        # 工作流输入变量是 text
        inputs = {
            "text": combined_text
        }
        
        logger.info(f"调用Dify工作流: {PUBLIC_INTERPRETATION_WORKFLOW_BASE_URL}/workflows/run")
        logger.info(f"输入文本长度: {len(combined_text)} 字符（已限制为255字符）")
        
        # 使用DifyClient调用工作流
        resp = public_interpretation_workflow_client.run_workflow(inputs, user_id=user_id)
        
        logger.info(f"Dify工作流返回: {json.dumps(resp, ensure_ascii=False, indent=2)}")
        
        # 解析返回结果 - 按照Dify API文档格式
        result_text = ""
        
        # Dify工作流返回格式：{"data": {"outputs": {...}}}
        if "data" in resp:
            data = resp["data"]
            outputs = data.get("outputs", {})
            
            # 从outputs中提取结果文本
            if isinstance(outputs, dict):
                # 尝试常见的输出字段名
                for key in ["text", "result", "answer", "output", "content", "summary", "interpretation"]:
                    if key in outputs:
                        val = outputs[key]
                        if isinstance(val, str) and val.strip():
                            result_text = val.strip()
                            logger.info(f"从outputs字段 '{key}' 提取到结果（长度: {len(result_text)}）")
                            break
                        elif isinstance(val, (dict, list)):
                            # 如果是复杂类型，转换为字符串
                            result_text = json.dumps(val, ensure_ascii=False, indent=2)
                            logger.info(f"从outputs字段 '{key}' 提取到结果（复杂类型，长度: {len(result_text)}）")
                            break
                
                # 如果没找到，尝试找最长的字符串值
                if not result_text:
                    for key, value in outputs.items():
                        if isinstance(value, str) and len(value) > len(result_text):
                            result_text = value.strip()
                            logger.info(f"从outputs字段 '{key}' 提取到最长字符串（长度: {len(result_text)}）")
            
            elif isinstance(outputs, str):
                result_text = outputs.strip()
                logger.info(f"outputs是字符串类型（长度: {len(result_text)}）")
        
        # 如果仍然没有找到结果
        if not result_text:
            logger.warning(f"无法从工作流返回中提取结果。完整响应: {json.dumps(resp, ensure_ascii=False, indent=2)[:1000]}")
            return jsonify({
                "success": False,
                "error": "工作流执行成功，但返回结果为空。请检查工作流的输出节点配置。",
                "debug_info": {
                    "raw_response": resp
                }
            }), 200
        
        logger.info(f"最终结果文本长度: {len(result_text)} 字符")
        
        return jsonify({
            "success": True,
            "data": {
                "result": result_text
            }
        })
    
    except requests.exceptions.Timeout:
        logger.error("Dify工作流调用超时")
        return jsonify({
            "success": False,
            "error": "处理超时，请稍后重试或减少文件大小"
        }), 504
    
    except requests.exceptions.RequestException as e:
        logger.error(f"Dify工作流请求失败: {e}")
        return jsonify({
            "success": False,
            "error": f"网络请求失败: {str(e)}"
        }), 500
    
    except Exception as e:
        logger.error(f"处理文件失败: {e}", exc_info=True)
        return jsonify({
            "success": False,
            "error": f"处理失败: {str(e)}"
        }), 500


@app.route("/dataset", methods=["GET"])
@login_required
def dataset_page() -> str:
    return render_template("dataset.html")


@app.route("/task/save", methods=["POST"])
@login_required
def save_task() -> str:
    task_id_raw = request.form.get("task_id")
    task = {
        "id": int(task_id_raw) if task_id_raw else None,
        "name": request.form.get("name", "").strip() or "未命名任务",
        "target_url": request.form.get("target_url", "").strip(),
        "frequency": request.form.get("frequency", "一次性"),
        "start_time": request.form.get("start_time", "").strip(),
        "rule_type": request.form.get("rule_type", "css"),
        "rule_text": request.form.get("rule_text", "").strip(),
        "start_page": request.form.get("start_page", "1"),
        "end_page": request.form.get("end_page", ""),
        "start_page": request.form.get("start_page", "1"),
        "end_page": request.form.get("end_page", ""),
        "output_path": request.form.get("output_path", "data/sichuan_news.csv"),
        "dataset_id": request.form.get("dataset_id", "").strip(),
    }
    TaskStore.upsert_task(task)
    return redirect(url_for("task_page"))


@app.route("/task/delete/<int:task_id>", methods=["POST"])
@login_required
def delete_task(task_id: int) -> str | flask.Response:
    TaskStore.delete_task(task_id)
    # 如果是 AJAX 请求，返回 JSON
    if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.accept_mimetypes.accept_json:
        return jsonify({"success": True})
    return redirect(url_for("task_page"))


@app.route("/task/run/<int:task_id>", methods=["POST"])
@login_required
def run_task(task_id: int) -> str:
    task = TaskStore.get_task(task_id)
    if task:
        state.start(task)
    return redirect(url_for("task_page"))


@app.route("/status", methods=["GET"])
def status_api() -> "flask.Response":
    return jsonify(state.to_dict())


# ------------------------ 知识库 API ------------------------
@app.route("/kb/overview", methods=["GET"])
@login_required
def kb_overview():
    def _load():
        # 获取知识库列表，这个一般不会失败
        try:
            datasets = kb_client.list_datasets()
        except Exception as e:
            logger.warning(f"获取知识库列表失败: {e}")
            datasets = {"data": [], "has_more": False, "limit": 20, "total": 0, "page": 1}
        
        documents = {"data": []}
        segments = {"data": []}
        dataset_detail = None
        dataset_id = kb_config.get("default_dataset_id") or ""
        document_id = kb_config.get("default_document_id") or ""
        
        # 如果有默认知识库，尝试获取其详情和文档
        if dataset_id:
            try:
                dataset_detail = kb_client.get_dataset_detail(dataset_id)
            except Exception as e:
                logger.warning(f"获取知识库详情失败 (ID: {dataset_id}): {e}")
                # 如果知识库不存在，清除配置
                kb_config["default_dataset_id"] = ""
                kb_config["default_document_id"] = ""
                save_kb_config()
                dataset_id = ""
            
            if dataset_id:  # 如果知识库存在
                try:
                    documents = kb_client.list_documents(dataset_id)
                except Exception as e:
                    logger.warning(f"获取文档列表失败 (DatasetID: {dataset_id}): {e}")
                    documents = {"data": []}
                
                # 如果有默认文档，尝试获取其分段
                if document_id:
                    try:
                        segments = kb_client.list_segments(dataset_id, document_id)
                    except Exception as e:
                        logger.warning(f"获取文档块列表失败 (DocID: {document_id}): {e}")
                        # 如果文档不存在，清除文档配置
                        kb_config["default_document_id"] = ""
                        save_kb_config()
                        segments = {"data": []}
        
        return {
            "config": kb_config,
            "datasets": datasets,
            "documents": documents,
            "segments": segments,
            "dataset_detail": dataset_detail,
        }

    return kb_action(_load)


@app.route("/kb/datasets", methods=["POST"])
@login_required
def kb_dataset_create():
    data = request.get_json(force=True)
    name = data.get("name", "").strip()
    description = data.get("description", "").strip()
    if not name:
        return jsonify({"success": False, "error": "知识库名称不能为空"}), 400
    return kb_action(lambda: kb_client.create_dataset(name, description))


@app.route("/kb/datasets/<dataset_id>", methods=["PATCH"])
@login_required
def kb_dataset_update(dataset_id: str):
    data = request.get_json(force=True)
    name = data.get("name")
    description = data.get("description")
    return kb_action(lambda: kb_client.update_dataset(dataset_id, name, description))


@app.route("/kb/datasets/<dataset_id>", methods=["DELETE"])
@login_required
def kb_dataset_delete(dataset_id: str):
    def _delete():
        kb_client.delete_dataset(dataset_id)
        if kb_config.get("default_dataset_id") == dataset_id:
            kb_config["default_dataset_id"] = ""
            kb_config["default_document_id"] = ""
            save_kb_config()

    return kb_action(_delete)


@app.route("/kb/datasets/<dataset_id>/default", methods=["POST"])
@login_required
def kb_dataset_set_default(dataset_id: str):
    kb_config["default_dataset_id"] = dataset_id
    kb_config["default_document_id"] = ""
    save_kb_config()
    return jsonify({"success": True, "data": kb_config})


@app.route("/kb/documents", methods=["POST"])
@login_required
def kb_document_create():
    dataset_id = kb_config.get("default_dataset_id")
    if not dataset_id:
        return jsonify({"success": False, "error": "请先设置默认知识库"}), 400
    data = request.get_json(force=True)
    name = data.get("name", "").strip() or "未命名文档"
    text = data.get("text", "").strip()
    if not text:
        return jsonify({"success": False, "error": "文档内容不能为空"}), 400
    return kb_action(lambda: kb_client.create_document_by_text(dataset_id, name, text))


@app.route("/kb/documents/<doc_id>/update-by-text", methods=["POST"])
@login_required
def kb_document_update(doc_id: str):
    dataset_id = kb_config.get("default_dataset_id")
    if not dataset_id:
        return jsonify({"success": False, "error": "请先设置默认知识库"}), 400
    data = request.get_json(force=True)
    name = data.get("name")
    text = data.get("text")
    if not name and not text:
        return jsonify({"success": False, "error": "请提供需要更新的内容"}), 400
    return kb_action(lambda: kb_client.update_document_by_text(dataset_id, doc_id, name=name, text=text))


@app.route("/kb/documents/<doc_id>", methods=["DELETE"])
@login_required
def kb_document_delete(doc_id: str):
    dataset_id = kb_config.get("default_dataset_id")
    if not dataset_id:
        return jsonify({"success": False, "error": "请先设置默认知识库"}), 400

    def _delete():
        kb_client.delete_document(dataset_id, doc_id)
        if kb_config.get("default_document_id") == doc_id:
            kb_config["default_document_id"] = ""
            save_kb_config()

    return kb_action(_delete)


@app.route("/kb/documents/<doc_id>/default", methods=["POST"])
@login_required
def kb_document_set_default(doc_id: str):
    dataset_id = kb_config.get("default_dataset_id")
    if not dataset_id:
        return jsonify({"success": False, "error": "请先设置默认知识库"}), 400
    kb_config["default_document_id"] = doc_id
    save_kb_config()
    return jsonify({"success": True, "data": kb_config})


@app.route("/kb/segments", methods=["POST"])
@login_required
def kb_segment_create():
    dataset_id = kb_config.get("default_dataset_id")
    doc_id = kb_config.get("default_document_id")
    if not dataset_id or not doc_id:
        return jsonify({"success": False, "error": "请先设置默认知识库和文档"}), 400
    data = request.get_json(force=True)
    text = data.get("text", "").strip()
    if not text:
        return jsonify({"success": False, "error": "文档块内容不能为空"}), 400
    return kb_action(lambda: kb_client.create_segment(dataset_id, doc_id, text))


@app.route("/kb/segments/<seg_id>", methods=["PATCH"])
@login_required
def kb_segment_update(seg_id: str):
    dataset_id = kb_config.get("default_dataset_id")
    doc_id = kb_config.get("default_document_id")
    if not dataset_id or not doc_id:
        return jsonify({"success": False, "error": "请先设置默认知识库和文档"}), 400
    data = request.get_json(force=True)
    text = data.get("text", "").strip()
    if not text:
        return jsonify({"success": False, "error": "文档块内容不能为空"}), 400
    return kb_action(lambda: kb_client.update_segment(dataset_id, doc_id, seg_id, text))


@app.route("/kb/segments/<seg_id>", methods=["DELETE"])
@login_required
def kb_segment_delete(seg_id: str):
    dataset_id = kb_config.get("default_dataset_id")
    doc_id = kb_config.get("default_document_id")
    if not dataset_id or not doc_id:
        return jsonify({"success": False, "error": "请先设置默认知识库和文档"}), 400

    def _delete():
        kb_client.delete_segment(dataset_id, doc_id, seg_id)

    return kb_action(_delete)


def _load_news_from_txt(path: Path, limit: Optional[int] = None) -> list[dict]:
    if not path.exists():
        return []
    items: list[dict] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                items.append(json.loads(line))
            except json.JSONDecodeError:
                continue
            if limit and len(items) >= limit:
                break
    return items


@app.route("/kb/import-news", methods=["POST"])
@login_required
def kb_import_news():
    dataset_id = kb_config.get("default_dataset_id")
    if not dataset_id:
        return jsonify({"success": False, "error": "请先设置默认知识库"}), 400
    data = request.get_json(force=True)
    txt_path = Path(data.get("txt_path") or DEFAULT_TXT_EXPORT)
    limit = data.get("limit")
    doc_name = data.get("doc_name") or f"四川新闻同步-{time.strftime('%Y%m%d-%H%M')}"
    try:
        limit_val = int(limit) if limit else None
    except (TypeError, ValueError):
        limit_val = None
    items = _load_news_from_txt(txt_path, limit_val)
    if not items:
        return jsonify({"success": False, "error": "未找到可导入的爬虫数据"}), 400

    sections = []
    for item in items:
        title = item.get("title") or "未命名标题"
        url = item.get("url") or ""
        source = item.get("source") or ""
        content = item.get("content") or ""
        sections.append(
            f"标题：{title}\n来源：{source}\n链接：{url}\n正文：\n{content}".strip()
        )

    text = "\n\n---\n\n".join(sections)
    return kb_action(
        lambda: kb_client.create_document_by_text(
            dataset_id,
            doc_name,
            text,
            doc_language="中文",
        )
    )

# ------------------------ 报告生成 ------------------------
def generate_pdf_report(title: str, content: str) -> BytesIO:
    """生成 PDF 报告"""
    buffer = BytesIO()
    c = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    
    # 注册中文字体 (尝试使用系统字体，或者回退到默认)
    # Windows 常见字体路径
    font_path = "C:\\Windows\\Fonts\\simhei.ttf"
    try:
        pdfmetrics.registerFont(TTFont('SimHei', font_path))
        c.setFont('SimHei', 16)
    except Exception:
        # 如果找不到黑体，尝试微软雅黑
        try:
            font_path = "C:\\Windows\\Fonts\\msyh.ttc"
            pdfmetrics.registerFont(TTFont('SimHei', font_path))
            c.setFont('SimHei', 16)
        except Exception:
             # 再失败则不设置中文字体，可能会乱码，但保证流程跑通
             pass

    # 绘制标题
    c.drawCentredString(width / 2, height - 50, title)
    
    # 绘制内容 (简单的自动换行处理)
    c.setFont('SimHei', 12)
    text_object = c.beginText(40, height - 80)
    
    # 简单的按行分割，实际生产环境可能需要更复杂的文本折行处理
    lines = content.split('\n')
    y = height - 80
    
    for line in lines:
        # 这里做一个极简的字符长度切分
        # 假设一行能放下 40 个中文字符
        charts_per_line = 40
        for i in range(0, len(line), charts_per_line):
             sub_line = line[i:i+charts_per_line]
             text_object.textLine(sub_line)
             
        # 如果 textObject 主要超出页面，需要新建页 (简化处理：暂不分页)
        
    c.drawText(text_object)
    c.showPage()
    c.save()
    
    buffer.seek(0)
    return buffer

@app.route("/report-gen", methods=["GET"])
@login_required
def report_gen_page():
    return render_template("report_gen.html")

@app.route("/report-gen", methods=["POST"])
@login_required
def report_gen_submit():
    query = request.form.get("query", "").strip()
    if not query:
        return "请输入检索内容", 400
        
    try:
        user_id = "user-001"
        inputs = {"query": query}
        outputs = {}

        # 1. 尝试直接调用（增加了超时时间）
        try:
            # 使用 workflow_client 调用工作流
            resp = workflow_client.run_workflow(inputs, user_id=user_id)
            data = resp.get("data", {})
            outputs = data.get("outputs") or {}
        except (requests.exceptions.ReadTimeout, requests.exceptions.Timeout):
            logger.warning("工作流调用超时，尝试从日志获取结果...")
            # 2. 如果超时，尝试从日志中获取最近一次成功的记录
            # 这里的逻辑是：如果超时了，可能后端还在跑，或者已经跑完了但没返回。
            # 我们简单地等待几秒然后查日志 (或者轮询)
            # 考虑到用户体验，这里做一个简单的重试查日志逻辑
            found = False
            # 增加轮询次数：30次 * 2秒 = 60秒
            for _ in range(30): 
                time.sleep(2) # 每次间隔 2 秒
                try:
                    # 获取最近的日志 (不传 keyword)，使用 workflow_client
                    logs_resp = workflow_client.get_workflow_logs(user_id, page=1, limit=5)
                    data_list = logs_resp.get("data", [])
                    if data_list:
                        # 找最新的一个
                        latest_run = data_list[0]
                        run_detail = latest_run.get("workflow_run", {})

                        # 检查状态
                        status = run_detail.get("status")
                        if status == "succeeded":
                             if latest_run.get("outputs"):
                                 outputs = latest_run.get("outputs")
                                 found = True
                                 break
                        elif status == "failed" or status == "stopped":
                             # 如果明确失败了，就不用等了
                             break
                        # 如果是 running，继续等
                except Exception as e:
                    logger.warning(f"查日志失败: {e}")
            
            if not found:
                 raise Exception("生成超时且无法从日志获取结果，请稍后重试。")

        # 3. 整理结果生成 PDF
        final_text = ""
        report_title = f"关于“{query}”的分析报告"
        
        if isinstance(outputs, dict):
             for k, v in outputs.items():
                 # 简单过滤一些非文本字段
                 if isinstance(v, (str, int, float)):
                     final_text += f"【{k}】\n{v}\n\n"
        elif isinstance(outputs, str):
            final_text = outputs
        else:
            final_text = str(outputs)
            
        if not final_text.strip():
            final_text = "未检索到有效内容或工作流未返回相关数据。"

        # 生成 PDF
        pdf_buffer = generate_pdf_report(report_title, final_text)
        
        # 保存到 reports 目录
        filename = f"report_{int(time.time())}.pdf"
        file_path = REPORTS_DIR / filename
        with open(file_path, "wb") as f:
            f.write(pdf_buffer.getvalue())
        
        from flask import send_file
        pdf_buffer.seek(0)
        return send_file(
            pdf_buffer,
            as_attachment=True,
            download_name=filename,
            mimetype="application/pdf"
        )
        
    except Exception as e:
        logger.error(f"报告生成失败: {e}", exc_info=True)
        return f"报告生成失败: {str(e)}", 500


def _parse_start_time_str(s: str) -> float | None:
    """解析任务配置中的开始时间（yyyy/MM/dd HH:mm），返回时间戳。"""
    s = (s or "").strip()
    if not s:
        return None
    for fmt in ("%Y/%m/%d %H:%M", "%Y-%m-%d %H:%M"):
        try:
            t = time.strptime(s, fmt)
            return time.mktime(t)
        except Exception:
            continue
    return None


def _should_run_task_auto(task: dict) -> bool:
    """根据 frequency + start_time 判断任务是否应由自动调度执行。"""
    freq = task.get("frequency") or "一次性"
    if freq == "一次性":
        return False

    now = time.time()
    start_ts = _parse_start_time_str(task.get("start_time", ""))
    if start_ts and now < start_ts:
        return False

    if freq == "每小时":
        interval = 3600
    elif freq == "每天":
        interval = 86400
    else:
        # 未知频率暂不自动执行
        return False

    last_ts = ExecutionStore.get_last_run_ts(task["id"])
    if last_ts is None:
        # 从未执行过，且已过开始时间，可以执行
        return True
    return now - last_ts >= interval


def scheduler_loop() -> None:
    """简单自动调度线程：根据任务配置定时触发爬虫。"""
    logger.info("启动自动调度线程")
    while True:
        try:
            if not state.running:
                tasks = TaskStore.list_tasks()
                for task in tasks:
                    if _should_run_task_auto(task):
                        logger.info(
                            f"自动调度任务：{task.get('name')} (id={task.get('id')})，频率={task.get('frequency')}"
                        )
                        state.start(task)
                        break  # 一次只启动一个任务
        except Exception as exc:  # noqa: BLE001
            logger.error(f"调度线程异常: {exc}", exc_info=True)
        time.sleep(30)


def start_scheduler() -> None:
    t = Thread(target=scheduler_loop, daemon=True)
    t.start()



# ------------------------ 报告管理 API ------------------------

@app.route("/reports", methods=["GET"])
@login_required
def reports_page():
    """报告管理页面"""
    # 列出所有 PDF 文件
    reports = []
    if REPORTS_DIR.exists():
        for f in REPORTS_DIR.glob("*.pdf"):
            stat = f.stat()
            reports.append({
                "name": f.name,
                "size": f"{stat.st_size / 1024:.1f} KB",
                "ctime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_ctime)),
                "timestamp": stat.st_ctime
            })
    # 按时间倒序
    reports.sort(key=lambda x: x["timestamp"], reverse=True)
    return render_template("reports.html", reports=reports)


@app.route("/reports/download/<filename>")
@login_required
def report_download(filename: str):
    safe_name = Path(filename).name
    file_path = REPORTS_DIR / safe_name
    if not file_path.exists():
        return "文件不存在", 404
    return flask.send_file(
        file_path,
        as_attachment=True,
        download_name=safe_name,
        mimetype="application/pdf"
    )


@app.route("/reports/delete/<filename>", methods=["POST"])
@login_required
def report_delete(filename: str):
    safe_name = Path(filename).name
    file_path = REPORTS_DIR / safe_name
    if file_path.exists():
        file_path.unlink()
    return redirect(url_for("reports_page"))


# ------------------------ 仪表盘数据 API ------------------------

@app.route("/dashboard/regional", methods=["GET"])
@login_required
def regional_dashboard():
    return render_template("regional_dashboard.html")

@app.route("/api/stats/regional", methods=["GET"])
@login_required
def regional_stats():
    # Mock data for China map - Conference and Policy Statistics
    # Value represents: conference/policy activity intensity
    data = [
        {"name": "北京", "value": 150, "level": "high"},
        {"name": "上海", "value": 120, "level": "high"},
        {"name": "广东", "value": 200, "level": "high"},
        {"name": "四川", "value": 80, "level": "medium"},
        {"name": "重庆", "value": 90, "level": "medium"},
        {"name": "浙江", "value": 110, "level": "medium"},
        {"name": "江苏", "value": 130, "level": "medium"},
        {"name": "山东", "value": 70, "level": "low"},
        {"name": "湖北", "value": 60, "level": "low"},
        {"name": "湖南", "value": 50, "level": "low"},
    ]
    return jsonify({"data": data})

@app.route("/api/stats", methods=["GET"])
@login_required
def dashboard_stats():
    """返回仪表盘所需的统计数据 (ECharts)"""
    
    # 1. 爬虫任务统计 (Crawler)
    tasks = TaskStore.list_tasks()
    task_count = len(tasks)
    running_count = 1 if state.running else 0
    
    # 2. 知识库统计 (Knowledge Base)
    sources_count = len(CRAWL_SOURCES)
    
    # 获取所有知识库的文档统计
    kb_total_docs = 0
    kb_datasets = []
    try:
        datasets_resp = kb_client.list_datasets()
        kb_datasets = datasets_resp.get("data", [])
        # 统计所有知识库的文档总数
        for dataset in kb_datasets:
            try:
                detail = kb_client.get_dataset_detail(dataset.get("id", ""))
                kb_total_docs += detail.get("document_count", 0)
            except Exception:
                continue
    except Exception:
        pass

    # 3. 报告统计 (Reports)
    report_count = 0
    if REPORTS_DIR.exists():
        report_count = len(list(REPORTS_DIR.glob("*.pdf")))
    
    # 4. 执行记录统计
    executions = ExecutionStore.list_executions(limit=1000)
    execution_count = len(executions)
    success_count = sum(1 for e in executions if e.get("status") == "success")
    
    # 5. 工作流使用统计（模拟，可以根据实际日志统计）
    workflow_usage = {
        "regional": 0,  # 各地政企舆情
        "public_focus": 0,  # 群众焦点
        "policy_interp": 0,  # 今日政策解读
        "report_gen": 0  # 报告生成
    }
        
    return jsonify({
        "crawler": {
            "total_tasks": task_count,
            "running": running_count,
            "sources": sources_count,
            "executions": execution_count,
            "success_count": success_count
        },
        "kb": {
            "doc_count": kb_total_docs,
            "dataset_count": len(kb_datasets),
            "composition": [
                {"name": "爬虫任务", "value": task_count},
                {"name": "知识库文档", "value": kb_total_docs},
                {"name": "生成报告", "value": report_count},
                {"name": "执行记录", "value": execution_count}
            ]
        },
        "reports": {
            "total": report_count
        },
        "workflows": workflow_usage
    })

# ------------------------ 会议政策工作流 API ------------------------

@app.route("/api/conferences/update", methods=["POST"])
@login_required
def update_conferences():
    """触发会议政策工作流，获取并解析会议数据"""
    try:
        user_id = "conference-user-001"
        inputs = {"site": "会议"}  # 工作流期望的参数名是 "site"
        
        # 调用会议工作流
        logger.info("开始调用会议政策工作流...")
        logger.info(f"Base URL: {CONFERENCE_WORKFLOW_BASE_URL}")
        logger.info(f"API Key: {CONFERENCE_WORKFLOW_API_KEY[:20]}...")
        logger.info(f"发送参数: inputs={inputs}, user_id={user_id}")
        
        try:
            resp = conference_workflow_client.run_workflow(inputs, user_id=user_id)
        except Exception as e:
            logger.error(f"工作流调用失败: {e}")
            if hasattr(e, 'response'):
                logger.error(f"响应状态码: {e.response.status_code}")
                logger.error(f"响应内容: {e.response.text}")
            raise
        
        # 解析输出
        data = resp.get("data", {})
        outputs = data.get("outputs") or {}
        
        logger.info(f"工作流返回的outputs结构: {outputs}")
        
        # 获取工作流返回的文本内容
        # 工作流返回格式: {"1": ["字符串1", "字符串2", ...]}
        raw_text = ""
        if isinstance(outputs, dict):
            # 检查是否有 "1" 键（工作流特定格式）
            if "1" in outputs and isinstance(outputs["1"], list):
                # 合并数组中的所有字符串
                raw_text = "\n".join(outputs["1"])
            else:
                # 尝试常见的输出字段名
                for key in ["text", "result", "output", "content"]:
                    if key in outputs:
                        val = outputs[key]
                        if isinstance(val, list):
                            raw_text = "\n".join(str(v) for v in val)
                        else:
                            raw_text = str(val)
                        break
                # 如果没找到，使用第一个字符串值
                if not raw_text:
                    for v in outputs.values():
                        if isinstance(v, str) and v.strip():
                            raw_text = v
                            break
                        elif isinstance(v, list):
                            raw_text = "\n".join(str(item) for item in v)
                            break
        elif isinstance(outputs, str):
            raw_text = outputs
        
        logger.info(f"工作流返回内容（前500字符）: {raw_text[:500]}...")
        
        # 解析格式: "地点+会议名称\n地点+会议名称\n..."
        conferences_by_location = {}
        total = 0
        
        if raw_text:
            lines = raw_text.strip().split('\n')
            for line in lines:
                line = line.strip()
                if not line or '+' not in line:
                    continue
                
                # 分割地点和会议名称
                parts = line.split('+', 1)
                if len(parts) == 2:
                    location = parts[0].strip()
                    meeting_name = parts[1].strip()
                    
                    if location not in conferences_by_location:
                        conferences_by_location[location] = []
                    conferences_by_location[location].append(meeting_name)
                    total += 1
        
        # 更新全局数据
        conference_data["conferences"] = conferences_by_location
        conference_data["total_count"] = total
        conference_data["regions_count"] = len(conferences_by_location)
        # 本月新增假设为总数的30%左右
        conference_data["monthly_new"] = int(total * 0.3)
        conference_data["last_updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
        
        logger.info(f"解析完成: 共 {total} 个会议，覆盖 {len(conferences_by_location)} 个地区")
        
        return jsonify({
            "success": True,
            "data": {
                "conferences": conferences_by_location,
                "stats": {
                    "total_count": conference_data["total_count"],
                    "monthly_new": conference_data["monthly_new"],
                    "regions_count": conference_data["regions_count"],
                    "implementation_rate": 89.2,  # 固定值
                    "last_updated": conference_data["last_updated"]
                }
            }
        })
        
    except Exception as e:
        logger.error(f"会议工作流执行失败: {e}", exc_info=True)
        return jsonify({
            "success": False,
            "error": f"工作流执行失败: {str(e)}"
        }), 500


@app.route("/api/conferences/stats", methods=["GET"])
@login_required
def get_conference_stats():
    """获取当前会议统计数据（不触发工作流）"""
    return jsonify({
        "success": True,
        "data": {
            "conferences": conference_data["conferences"],
            "stats": {
                "total_count": conference_data["total_count"],
                "monthly_new": conference_data["monthly_new"],
                "regions_count": conference_data["regions_count"],
                "last_updated": conference_data["last_updated"]
            }
        }
    })


@app.route("/api/conferences/chat", methods=["POST"])
@login_required
def conference_chat():
    """AI对话接口 - 使用硅基流动API"""
    try:
        data = request.get_json()
        question = data.get("question", "").strip()
        
        if not question:
            return jsonify({"success": False, "error": "问题不能为空"}), 400
        
        # 构建上下文：当前会议数据
        context = "当前会议数据摘要：\n"
        if conference_data["conferences"]:
            for location, meetings in conference_data["conferences"].items():
                context += f"{location}: {len(meetings)}个会议\n"
                # 列举部分会议
                for i, meeting in enumerate(meetings[:3]):
                    context += f"  - {meeting}\n"
                if len(meetings) > 3:
                    context += f"  ... 还有{len(meetings)-3}个会议\n"
        else:
            context += "暂无会议数据，请先点击'更新会议'按钮。\n"
        
        context += f"\n总计{conference_data['total_count']}个会议，覆盖{conference_data['regions_count']}个地区。"
        
        # 调用硅基流动API
        # 根据API文档：https://docs.siliconflow.cn/cn/api-reference/chat-completions/chat-completions
        headers = {
            "Authorization": f"Bearer {SILICONFLOW_API_KEY}",
            "Content-Type": "application/json"
        }
        
        payload = {
            "model": SILICONFLOW_MODEL,
            "messages": [
                {
                    "role": "system",
                    "content": f"你是一个会议政策分析助手。请基于以下会议数据回答用户问题：\n\n{context}\n\n请给出简洁、实际可行的分析和建议。"
                },
                {
                    "role": "user",
                    "content": question
                }
            ],
            "stream": False,
            "max_tokens": 2048,  # 增加token数
            "enable_thinking": True,  # 启用思考模式
            "thinking_budget": 1024,  # 思考预算
            "temperature": 0.7,
            "top_p": 0.9,
            "frequency_penalty": 0.0,
            "n": 1
        }
        
        logger.info(f"发送AI请求: {question}")
        
        response = requests.post(
            SILICONFLOW_API_URL, 
            headers=headers, 
            json=payload, 
            timeout=(10, 120)  # 增加超时时间
        )
        response.raise_for_status()
        
        result = response.json()
        choices = result.get("choices", [])
        if not choices:
            return jsonify({"success": False, "error": "API返回空响应"}), 500
        
        message = choices[0].get("message", {})
        answer = message.get("content", "")
        reasoning_content = message.get("reasoning_content", "")
        
        # 合并思考过程和回答
        if reasoning_content and answer:
            answer = f"{answer}\n\n【思考过程】\n{reasoning_content}"
        elif reasoning_content:
            answer = reasoning_content
        
        if not answer:
            return jsonify({"success": False, "error": "AI未返回有效响应"}), 500
        
        # 记录token使用情况
        usage = result.get("usage", {})
        logger.info(f"AI回答完成，使用token: {usage.get('total_tokens', 0)}")
        
        return jsonify({
            "success": True,
            "data": {
                "answer": answer,
                "question": question,
                "usage": usage
            }
        })
        
    except requests.exceptions.Timeout as e:
        logger.error(f"AI对话超时: {e}", exc_info=True)
        return jsonify({
            "success": False,
            "error": "请求超时，请稍后重试。"
        }), 504
    except requests.exceptions.RequestException as e:
        logger.error(f"AI对话网络错误: {e}", exc_info=True)
        return jsonify({
            "success": False,
            "error": f"网络请求失败: {str(e)}"
        }), 500
    except Exception as e:
        logger.error(f"AI对话失败: {e}", exc_info=True)
        return jsonify({
            "success": False,
            "error": f"AI对话失败: {str(e)}"
        }), 500


# ------------------------ 政策解读工作流 API ------------------------

@app.route("/policy-interpretation", methods=["GET"])
@login_required
def policy_interpretation_page():
    """今日政策解读页面"""
    return render_template("policy_interpretation.html")


@app.route("/api/policy-interpretation/analyze", methods=["POST"])
@login_required
def policy_interpretation_analyze():
    """调用政策解读工作流"""
    try:
        data = request.get_json()
        query = data.get("query", "").strip()
        
        user_id = f"policy-user-{current_user.username if hasattr(current_user, 'username') else '001'}"
        
        # 构建提示词：根据输入的政策或活动进行解读，尽量泛化
        prompt = "根据输入的政策或活动进行解读，尽量泛化。请提供全面、深入的政策解读，包括政策背景、主要内容、影响和意义等方面的分析。"
        
        # 如果工作流支持输入参数，传递提示词
        # 根据Dify工作流的配置，可能需要使用不同的参数名（如"prompt", "query", "input"等）
        inputs = {}
        
        # 尝试多种可能的输入参数名
        # 如果工作流有输入变量，可以尝试这些参数名
        if query:
            # 如果有查询内容，添加到提示词中
            prompt = f"根据以下政策或活动进行解读，尽量泛化：{query}\n\n请提供全面、深入的政策解读，包括政策背景、主要内容、影响和意义等方面的分析。"
            inputs["query"] = query
            inputs["prompt"] = prompt
        else:
            # 如果没有查询内容，使用通用提示词
            inputs["prompt"] = prompt
            # 尝试其他可能的参数名
            inputs["input"] = prompt
            inputs["text"] = prompt
        
        logger.info(f"开始调用政策解读工作流，提示词: {prompt[:50]}...")
        
        try:
            resp = policy_interpretation_client.run_workflow(inputs, user_id=user_id)
        except Exception as e:
            logger.error(f"政策解读工作流调用失败: {e}")
            if hasattr(e, 'response'):
                logger.error(f"响应状态码: {e.response.status_code}")
                logger.error(f"响应内容: {e.response.text}")
            raise
        
        # 解析响应
        data_result = resp.get("data", {})
        outputs = data_result.get("outputs") or {}
        
        logger.info(f"政策解读工作流返回: {outputs}")
        
        # 提取文本内容
        result_text = ""
        if isinstance(outputs, dict):
            # 检查常见的输出字段
            for key in ["text", "result", "output", "content", "answer"]:
                if key in outputs:
                    val = outputs[key]
                    if isinstance(val, str):
                        result_text = val
                        break
                    elif isinstance(val, list):
                        result_text = "\n".join(str(v) for v in val)
                        break
            
            # 如果没找到，使用第一个字符串值
            if not result_text:
                for v in outputs.values():
                    if isinstance(v, str) and v.strip():
                        result_text = v
                        break
                    elif isinstance(v, list) and len(v) > 0:
                        result_text = "\n".join(str(item) for item in v)
                        break
        elif isinstance(outputs, str):
            result_text = outputs
        
        if not result_text:
            result_text = "工作流执行成功，但未返回文本内容。原始输出：" + str(outputs)
        
        # 清理错误信息：移除重复的"无法解析，日期不对"等错误提示
        if result_text:
            import re
            original_text = result_text  # 保存原始文本作为备选
            
            # 移除重复的错误信息行
            lines = result_text.split('\n')
            cleaned_lines = []
            seen_errors = set()
            
            for line in lines:
                line_stripped = line.strip()
                # 检查是否是错误信息
                if '无法解析' in line_stripped or '日期不对' in line_stripped:
                    # 如果是重复的错误信息，跳过
                    if line_stripped in seen_errors:
                        continue
                    seen_errors.add(line_stripped)
                    # 如果错误信息后面有实际内容，保留实际内容部分
                    if len(line_stripped) > 20:  # 如果错误信息后面还有内容
                        # 尝试提取错误信息后面的实际内容
                        error_pattern = r'无法解析[，,。.]*日期不对[，,。.]*\s*'
                        actual_content = re.sub(error_pattern, '', line_stripped, flags=re.IGNORECASE)
                        if actual_content and actual_content != line_stripped:
                            cleaned_lines.append(actual_content)
                            continue
                    # 如果只是错误信息，跳过
                    continue
                cleaned_lines.append(line)
            
            result_text = '\n'.join(cleaned_lines).strip()
            
            # 如果清理后为空或只有很少内容，使用原始文本但做基本清理
            if not result_text or len(result_text) < 10:
                # 使用原始文本，但移除重复的错误信息模式
                result_text = original_text
                # 移除重复的错误信息模式
                result_text = re.sub(r'无法解析[，,。.]*日期不对[，,。.]*\s*', '', result_text, flags=re.IGNORECASE)
                result_text = re.sub(r'无法解析[，,。.]*日期不对[，,。.]*\n+', '\n', result_text, flags=re.IGNORECASE | re.MULTILINE)
                # 移除所有只包含错误信息的行
                lines = result_text.split('\n')
                cleaned_lines = [line for line in lines if line.strip() and '无法解析' not in line.strip() and '日期不对' not in line.strip()]
                result_text = '\n'.join(cleaned_lines).strip()
                
                # 如果还是为空，保留原始文本
                if not result_text:
                    result_text = original_text
        
        return jsonify({
            "success": True,
            "data": {
                "result": result_text,
                "workflow_run_id": resp.get("workflow_run_id"),
                "raw_outputs": outputs
            }
        })
        
    except Exception as e:
        logger.error(f"政策解读工作流执行失败: {e}", exc_info=True)
        return jsonify({
            "success": False,
            "error": f"工作流执行失败: {str(e)}"
        }), 500


@app.route("/api/policy-interpretation/trend", methods=["GET"])
@login_required
def policy_interpretation_trend():
    """获取一周政策发布趋势数据（使用硅基流动AI生成）"""
    try:
        from datetime import datetime, timedelta
        
        # 生成过去7天的日期列表
        dates = []
        for i in range(6, -1, -1):  # 从6天前到今天
            date = datetime.now() - timedelta(days=i)
            dates.append(date.strftime("%m-%d"))
        
        logger.info("开始调用硅基流动AI生成一周政策发布趋势数据")
        
        # 构建提示词
        prompt = f"""请根据你的知识，生成过去一周（{dates[0]} 到 {dates[-1]}）中国国内发表的政策或法规数量数据。

要求：
1. 返回7天的数据，每天对应一个日期
2. 每天的政策数量应该是合理的整数（建议范围：5-50项）
3. 数据应该反映实际情况，周末可能略少，工作日可能略多
4. 返回格式为JSON，包含dates数组和counts数组

示例格式：
{{
    "dates": ["{dates[0]}", "{dates[1]}", "{dates[2]}", "{dates[3]}", "{dates[4]}", "{dates[5]}", "{dates[6]}"],
    "counts": [12, 15, 18, 20, 16, 14, 10]
}}

请只返回JSON数据，不要包含其他文字说明。"""
        
        # 调用硅基流动API
        headers = {
            "Authorization": f"Bearer {SILICONFLOW_API_KEY}",
            "Content-Type": "application/json"
        }
        
        payload = {
            "model": SILICONFLOW_MODEL,
            "messages": [
                {
                    "role": "system",
                    "content": "你是一个数据分析助手，专门生成政策发布统计数据。请严格按照JSON格式返回数据，不要添加任何解释文字。"
                },
                {
                    "role": "user",
                    "content": prompt
                }
            ],
            "stream": False,
            "max_tokens": 500,
            "temperature": 0.7,
            "top_p": 0.9
        }
        
        response = requests.post(
            SILICONFLOW_API_URL,
            headers=headers,
            json=payload,
            timeout=(10, 30)
        )
        response.raise_for_status()
        
        result = response.json()
        choices = result.get("choices", [])
        if not choices:
            raise Exception("API返回空响应")
        
        message = choices[0].get("message", {})
        answer = message.get("content", "").strip()
        
        if not answer:
            raise Exception("AI未返回有效响应")
        
        # 尝试从回答中提取JSON数据
        import re
        # 尝试提取JSON部分
        json_match = re.search(r'\{[^{}]*"dates"[^{}]*"counts"[^{}]*\}', answer, re.DOTALL)
        if json_match:
            answer = json_match.group(0)
        
        # 如果包含markdown代码块，提取内容
        if '```' in answer:
            json_match = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', answer, re.DOTALL)
            if json_match:
                answer = json_match.group(1)
        
        # 解析JSON
        try:
            trend_data = json.loads(answer)
            if "dates" in trend_data and "counts" in trend_data:
                # 确保数据格式正确
                dates_result = trend_data.get("dates", dates)
                counts_result = trend_data.get("counts", [])
                
                # 如果数量不足7个，用默认值填充
                while len(counts_result) < 7:
                    counts_result.append(10 + len(counts_result))
                
                # 确保数量是整数且在合理范围内
                counts_result = [max(5, min(50, int(count))) for count in counts_result[:7]]
                
                logger.info(f"成功生成政策趋势数据: {dates_result}, {counts_result}")
                
                return jsonify({
                    "success": True,
                    "data": {
                        "dates": dates_result[:7],
                        "counts": counts_result[:7]
                    }
                })
            else:
                raise ValueError("返回数据格式不正确")
        except json.JSONDecodeError as e:
            logger.error(f"JSON解析失败: {e}, 原始回答: {answer}")
            # 如果解析失败，生成模拟数据
            import random
            counts = [random.randint(10, 25) for _ in range(7)]
            return jsonify({
                "success": True,
                "data": {
                    "dates": dates,
                    "counts": counts
                }
            })
        
    except requests.exceptions.Timeout:
        logger.error("硅基流动API调用超时")
        # 返回模拟数据
        from datetime import datetime, timedelta
        dates = []
        for i in range(6, -1, -1):
            date = datetime.now() - timedelta(days=i)
            dates.append(date.strftime("%m-%d"))
        import random
        counts = [random.randint(10, 25) for _ in range(7)]
        return jsonify({
            "success": True,
            "data": {
                "dates": dates,
                "counts": counts
            }
        })
    
    except requests.exceptions.RequestException as e:
        logger.error(f"硅基流动API请求失败: {e}")
        # 返回模拟数据
        from datetime import datetime, timedelta
        dates = []
        for i in range(6, -1, -1):
            date = datetime.now() - timedelta(days=i)
            dates.append(date.strftime("%m-%d"))
        import random
        counts = [random.randint(10, 25) for _ in range(7)]
        return jsonify({
            "success": True,
            "data": {
                "dates": dates,
                "counts": counts
            }
        })
    
    except Exception as e:
        logger.error(f"获取政策趋势数据失败: {e}", exc_info=True)
        # 返回模拟数据作为备选
        from datetime import datetime, timedelta
        dates = []
        for i in range(6, -1, -1):
            date = datetime.now() - timedelta(days=i)
            dates.append(date.strftime("%m-%d"))
        import random
        counts = [random.randint(10, 25) for _ in range(7)]
        return jsonify({
            "success": True,
            "data": {
                "dates": dates,
                "counts": counts
            }
        })


# ------------------------ 群众焦点 API ------------------------

@app.route("/public-focus", methods=["GET"])
@login_required
def public_focus_page():
    """群众焦点页面"""
    return render_template("public_focus.html")


@app.route("/api/public-focus/update", methods=["POST"])
@login_required
def public_focus_update():
    """调用Dify工作流更新群众焦点数据"""
    try:
        user_id = f"public-focus-user-{current_user.username if hasattr(current_user, 'username') else '001'}"
        # 根据Dify工作流API文档，执行工作流
        # 工作流需要start参数，默认值为"政策"
        inputs = {
            "start": "政策"  # 根据错误提示，这是必需的输入参数
        }
        
        logger.info("开始调用群众焦点工作流...")
        logger.info(f"Base URL: {PUBLIC_FOCUS_WORKFLOW_BASE_URL}")
        logger.info(f"API Key: {PUBLIC_FOCUS_WORKFLOW_API_KEY}")
        logger.info(f"User ID: {user_id}")
        logger.info(f"Inputs: {inputs}")
        
        try:
            # 直接调用Dify API，增强错误处理
            url = f"{PUBLIC_FOCUS_WORKFLOW_BASE_URL.rstrip('/')}/workflows/run"
            headers = {
                "Authorization": f"Bearer {PUBLIC_FOCUS_WORKFLOW_API_KEY}",
                "Content-Type": "application/json"
            }
            data = {
                "inputs": inputs,
                "response_mode": "blocking",
                "user": user_id
            }
            
            logger.info(f"请求URL: {url}")
            logger.info(f"请求数据: {data}")
            
            resp = requests.post(url, headers=headers, json=data, timeout=300)
            
            # 详细记录响应
            logger.info(f"响应状态码: {resp.status_code}")
            logger.info(f"响应头: {resp.headers}")
            
            if resp.status_code != 200:
                error_text = resp.text
                logger.error(f"工作流调用失败，状态码: {resp.status_code}, 响应: {error_text}")
                try:
                    error_json = resp.json()
                    error_msg = error_json.get("message", error_json.get("error", error_text))
                except:
                    error_msg = error_text
                raise Exception(f"工作流调用失败 ({resp.status_code}): {error_msg}")
            
            resp.raise_for_status()
            workflow_resp = resp.json()
            logger.info(f"响应数据: {workflow_resp}")
            
        except requests.exceptions.HTTPError as e:
            logger.error(f"HTTP错误: {e}")
            if hasattr(e, 'response') and e.response is not None:
                try:
                    error_data = e.response.json()
                    error_msg = error_data.get("message", error_data.get("error", str(e)))
                except:
                    error_msg = e.response.text or str(e)
                logger.error(f"错误详情: {error_msg}")
                raise Exception(f"工作流调用失败: {error_msg}")
            raise
        except Exception as e:
            logger.error(f"群众焦点工作流调用失败: {e}", exc_info=True)
            if hasattr(e, 'response') and e.response is not None:
                logger.error(f"响应状态码: {e.response.status_code}")
                logger.error(f"响应内容: {e.response.text}")
            raise
        
        # 解析响应
        # 根据Dify API文档：https://docs.dify.ai/api-reference/%E5%B7%A5%E4%BD%9C%E6%B5%81%E6%89%A7%E8%A1%8C/%E6%89%A7%E8%A1%8C-workflow
        # Dify工作流返回格式：{"data": {"outputs": {...}}}
        resp_data = workflow_resp
        
        logger.info(f"完整响应: {resp_data}")
        
        # 提取data字段
        data = resp_data.get("data", {})
        if not data:
            # 如果响应直接就是outputs
            data = resp_data
        
        outputs = data.get("outputs", {})
        if not outputs and isinstance(data, dict):
            # 尝试直接获取outputs
            outputs = data
        
        logger.info(f"解析后的outputs: {outputs}")
        
        # 提取answer字段（根据用户提供的输出格式）
        answer = ""
        if isinstance(outputs, dict):
            answer = outputs.get("answer", "")
            if not answer:
                # 尝试其他可能的字段名
                for key in ["summary", "result", "content", "text", "output"]:
                    if key in outputs:
                        answer = outputs[key]
                        break
        elif isinstance(outputs, str):
            answer = outputs
        
        # 如果还是没有，尝试从整个响应中查找
        if not answer:
            if "answer" in resp_data:
                answer = resp_data["answer"]
            elif isinstance(resp_data, str):
                answer = resp_data
        
        if not answer:
            logger.warning(f"无法从响应中提取answer，完整响应: {resp_data}")
            return jsonify({
                "success": False,
                "error": f"工作流未返回有效数据。响应格式: {type(outputs)}，内容: {str(outputs)[:200]}"
            }), 500
        
        # 解析行业咨询统计数据（从answer中提取或模拟数据）
        # 这里可以根据实际工作流输出调整
        chart_data = parse_industry_stats(answer)
        
        # 更新缓存
        public_focus_data["summary"] = answer
        public_focus_data["chart_data"] = chart_data
        public_focus_data["last_updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
        
        return jsonify({
            "success": True,
            "data": {
                "summary": answer,
                "chart_data": chart_data
            }
        })
        
    except requests.exceptions.Timeout as e:
        logger.error(f"群众焦点工作流超时: {e}", exc_info=True)
        return jsonify({
            "success": False,
            "error": "请求超时，请稍后重试"
        }), 504
    except Exception as e:
        logger.error(f"群众焦点工作流执行失败: {e}", exc_info=True)
        return jsonify({
            "success": False,
            "error": f"工作流执行失败: {str(e)}"
        }), 500


def parse_industry_stats(summary_text):
    """从总结文本中解析行业统计数据，如果无法解析则返回模拟数据"""
    # 根据总结文本中的关键词提取行业信息
    industries = {
        "就业": 0,
        "社保": 0,
        "教育": 0,
        "医疗": 0,
        "住房": 0,
        "环保": 0,
        "其他": 0
    }
    
    # 简单的关键词匹配统计
    text_lower = summary_text.lower()
    if "就业" in text_lower or "岗位" in text_lower:
        industries["就业"] += 3
    if "社保" in text_lower or "养老" in text_lower or "失业" in text_lower or "工伤" in text_lower:
        industries["社保"] += 4
    if "教育" in text_lower:
        industries["教育"] += 2
    if "医疗" in text_lower or "就医" in text_lower:
        industries["医疗"] += 2
    if "住房" in text_lower:
        industries["住房"] += 1
    if "环保" in text_lower or "环境" in text_lower:
        industries["环保"] += 1
    
    # 转换为图表数据格式
    chart_data = []
    for industry, count in industries.items():
        if count > 0:
            chart_data.append({
                "value": count,
                "name": industry
            })
    
    # 如果没有数据，返回默认数据
    if not chart_data:
        chart_data = [
            {"value": 35, "name": "就业"},
            {"value": 28, "name": "社保"},
            {"value": 15, "name": "教育"},
            {"value": 12, "name": "医疗"},
            {"value": 6, "name": "住房"},
            {"value": 4, "name": "环保"}
        ]
    
    return chart_data


@app.route("/api/public-focus/summary", methods=["GET"])
@login_required
def public_focus_summary():
    """获取群众焦点总结数据"""
    try:
        # 优先从缓存获取
        if public_focus_data.get("summary"):
            return jsonify({
                "success": True,
                "data": {
                    "summary": public_focus_data["summary"]
                }
            })
        
        # 如果缓存为空，尝试调用工作流
        user_id = f"public-focus-user-{current_user.username if hasattr(current_user, 'username') else '001'}"
        inputs = {"start": "政策"}  # 工作流必需的输入参数
        
        try:
            resp = public_focus_workflow_client.run_workflow(inputs, user_id=user_id)
            data = resp.get("data", {})
            outputs = data.get("outputs") or {}
            answer = outputs.get("answer", "")
            
            if not answer:
                for key in ["summary", "result", "content", "text"]:
                    if key in outputs:
                        answer = outputs[key]
                        break
            
            if answer:
                # 更新缓存
                public_focus_data["summary"] = answer
                public_focus_data["last_updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
                
                return jsonify({
                    "success": True,
                    "data": {
                        "summary": answer
                    }
                })
        except Exception as e:
            logger.warning(f"获取总结失败: {e}")
        
        # 如果获取失败，返回示例数据
        default_summary = "今日收到群众关于就业和社保政策的咨询较为集中，主要围绕最新公布的1-9月就业和社保数据展开。通过统计分析，群众最为关心的问题主要集中在以下几个方面：\n\n第一，关于新增就业岗位的具体分布情况，许多群众咨询这些新增就业主要分布在哪些行业和地区，特别是本地区的就业机会增长情况。\n\n第二，针对重点群体就业帮扶政策，不少群众询问具体的帮扶措施如何申请，哪些人群符合重点群体标准，以及帮扶政策的具体实施细则。\n\n第三，关于社保参保和待遇问题，群众普遍关心基本养老、失业、工伤保险的最新缴费标准、待遇水平以及跨地区转移接续的具体操作流程。\n\n第四，电子社保卡的使用问题成为热点，许多群众咨询电子社保卡的具体功能、申领方式以及在就医、社保查询等方面的具体应用场景。\n\n第五，就业稳定性相关问题也备受关注，群众询问在当前经济形势下，如何保障就业岗位的稳定性，以及失业后的再就业支持政策。\n\n第六，部分群众对社保覆盖率数据表示关注，咨询尚未参保人群的参保途径以及特殊群体的参保政策。\n\n从咨询趋势来看，群众对就业质量和社保待遇的实际获得感较为关注，反映出对民生保障政策落地见效的高度期待。建议后续加强政策解读和实施细则的宣传力度。"
        
        return jsonify({
            "success": True,
            "data": {
                "summary": default_summary
            }
        })
    except Exception as e:
        logger.error(f"获取总结失败: {e}", exc_info=True)
        return jsonify({
            "success": False,
            "error": f"获取总结失败: {str(e)}"
        }), 500


@app.route("/api/public-focus/stats", methods=["GET"])
@login_required
def public_focus_stats():
    """获取群众焦点统计数据（用于图表）"""
    try:
        # 优先从缓存获取
        if public_focus_data.get("chart_data"):
            return jsonify({
                "success": True,
                "data": {
                    "chart_data": public_focus_data["chart_data"]
                }
            })
        
        # 如果缓存为空，尝试从总结数据解析
        summary = public_focus_data.get("summary", "")
        if summary:
            chart_data = parse_industry_stats(summary)
            if chart_data:
                public_focus_data["chart_data"] = chart_data
                return jsonify({
                    "success": True,
                    "data": {
                        "chart_data": chart_data
                    }
                })
        
        # 如果都没有，返回默认数据
        default_chart_data = [
            {"value": 35, "name": "就业"},
            {"value": 28, "name": "社保"},
            {"value": 15, "name": "教育"},
            {"value": 12, "name": "医疗"},
            {"value": 6, "name": "住房"},
            {"value": 4, "name": "环保"}
        ]
        
        return jsonify({
            "success": True,
            "data": {
                "chart_data": default_chart_data
            }
        })
    except Exception as e:
        logger.error(f"获取统计数据失败: {e}", exc_info=True)
        # 返回默认数据
        return jsonify({
            "success": True,
            "data": {
                "chart_data": [
                    {"value": 35, "name": "就业"},
                    {"value": 28, "name": "社保"},
                    {"value": 15, "name": "教育"},
                    {"value": 12, "name": "医疗"},
                    {"value": 6, "name": "住房"},
                    {"value": 4, "name": "环保"}
                ]
            }
        })


@app.route("/api/public-focus/chat", methods=["POST"])
@login_required
def public_focus_chat():
    """AI咨询对话接口 - 使用硅基流动API"""
    try:
        data = request.get_json()
        question = data.get("question", "").strip()
        
        if not question:
            return jsonify({"success": False, "error": "问题不能为空"}), 400
        
        # 获取当前总结作为上下文（优先从缓存获取）
        context = ""
        summary = public_focus_data.get("summary", "")
        if summary:
            # 提取最后一段作为总结
            paragraphs = summary.split('\n\n')
            if paragraphs:
                context = paragraphs[-1].strip()
        else:
            # 如果缓存为空，尝试调用工作流
            try:
                user_id = f"public-focus-user-{current_user.username if hasattr(current_user, 'username') else '001'}"
                inputs = {"start": "政策"}  # 工作流必需的输入参数
                resp = public_focus_workflow_client.run_workflow(inputs, user_id=user_id)
                outputs = resp.get("data", {}).get("outputs") or {}
                answer = outputs.get("answer", "")
                if answer:
                    # 更新缓存
                    public_focus_data["summary"] = answer
                    public_focus_data["last_updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    # 提取最后一段作为总结
                    paragraphs = answer.split('\n\n')
                    if paragraphs:
                        context = paragraphs[-1].strip()
            except Exception as e:
                logger.warning(f"获取上下文失败: {e}")
        
        # 调用硅基流动API
        headers = {
            "Authorization": f"Bearer {SILICONFLOW_API_KEY}",
            "Content-Type": "application/json"
        }
        
        system_prompt = "你是一个专业的政策咨询助手。请基于以下群众咨询总结，回答用户的问题，并提供内容摘要和解读。"
        if context:
            system_prompt += f"\n\n当前群众咨询总结：\n{context}"
        
        payload = {
            "model": SILICONFLOW_MODEL,
            "messages": [
                {
                    "role": "system",
                    "content": system_prompt
                },
                {
                    "role": "user",
                    "content": question
                }
            ],
            "stream": False,
            "max_tokens": 2048,
            "enable_thinking": True,
            "thinking_budget": 1024,
            "temperature": 0.7,
            "top_p": 0.9,
            "frequency_penalty": 0.0,
            "n": 1
        }
        
        logger.info(f"发送AI咨询请求: {question}")
        
        response = requests.post(
            SILICONFLOW_API_URL,
            headers=headers,
            json=payload,
            timeout=(10, 120)
        )
        response.raise_for_status()
        
        result = response.json()
        choices = result.get("choices", [])
        if not choices:
            return jsonify({"success": False, "error": "API返回空响应"}), 500
        
        message = choices[0].get("message", {})
        answer = message.get("content", "")
        reasoning_content = message.get("reasoning_content", "")
        
        if reasoning_content and answer:
            answer = f"{answer}\n\n【思考过程】\n{reasoning_content}"
        elif reasoning_content:
            answer = reasoning_content
        
        if not answer:
            return jsonify({"success": False, "error": "AI未返回有效响应"}), 500
        
        usage = result.get("usage", {})
        logger.info(f"AI咨询回答完成，使用token: {usage.get('total_tokens', 0)}")
        
        return jsonify({
            "success": True,
            "data": {
                "answer": answer,
                "question": question,
                "usage": usage
            }
        })
        
    except requests.exceptions.Timeout as e:
        logger.error(f"AI咨询超时: {e}", exc_info=True)
        return jsonify({
            "success": False,
            "error": "请求超时，请稍后重试"
        }), 504
    except requests.exceptions.RequestException as e:
        logger.error(f"AI咨询网络错误: {e}", exc_info=True)
        return jsonify({
            "success": False,
            "error": f"网络请求失败: {str(e)}"
        }), 500
    except Exception as e:
        logger.error(f"AI咨询失败: {e}", exc_info=True)
        return jsonify({
            "success": False,
            "error": f"AI咨询失败: {str(e)}"
        }), 500


# ------------------------ 各领域政策解读 API ------------------------

@app.route("/domain-policies", methods=["GET"])
@login_required
def domain_policies_page():
    """各领域政策解读页面"""
    return render_template("domain_policies.html")


@app.route("/api/domain-policies/analyze", methods=["POST"])
@login_required
def domain_policies_analyze():
    """调用硅基流动AI分析各领域政策"""
    try:
        data = request.get_json()
        domain = data.get("domain", "").strip()
        
        # 定义领域提示词（优化为更简洁高效的提示）
        domain_prompts = {
            "economy": "请分析经济领域的最新政策，包括金融、市场、税收、财政、投资、企业、产业、就业、改革、贸易、供应链等方面。请提供2-3个具体政策名称及其详细解读，包括政策背景、主要内容、影响和意义。",
            "livelihood": "请分析民生领域的最新政策，包括社会保障、健康、扶贫、住房、福利、医疗、老龄化、贫困、公共服务等方面。请提供2-3个具体政策名称及其详细解读，包括政策背景、主要内容、影响和意义。",
            "environment": "请分析环保领域的最新政策，包括环境保护、污染治理、气候变化、生态保护、资源利用、可持续发展、节能、绿色发展等方面。请提供2-3个具体政策名称及其详细解读，包括政策背景、主要内容、影响和意义。",
            "education": "请分析教育领域的最新政策，包括教育改革、学校管理、教师发展、课程设置、教材建设、高等教育、职业教育、基础教育、考试制度等方面。请提供2-3个具体政策名称及其详细解读，包括政策背景、主要内容、影响和意义。"
        }
        
        domain_names = {
            "economy": "经济",
            "livelihood": "民生",
            "environment": "环保",
            "education": "教育"
        }
        
        if domain not in domain_prompts:
            return jsonify({"success": False, "error": "无效的领域"}), 400
        
        logger.info(f"调用硅基流动AI分析{domain_names.get(domain, domain)}领域政策")
        
        # 调用硅基流动API
        # 根据API文档：https://docs.siliconflow.cn/cn/api-reference/chat-completions/chat-completions
        headers = {
            "Authorization": f"Bearer {SILICONFLOW_API_KEY}",
            "Content-Type": "application/json"
        }
        
        # 根据API文档配置参数
        # 对于 deepseek-ai/DeepSeek-V3.1-Terminus，可以启用 thinking 模式
        # 不使用 function call，所以 enable_thinking 可以设为 True 或默认
        payload = {
            "model": SILICONFLOW_MODEL,
            "messages": [
                {
                    "role": "user",
                    "content": domain_prompts[domain]
                }
            ],
            "stream": False,
            "max_tokens": 4096,  # 增加最大token数，根据API文档建议保留缓冲
            "enable_thinking": True,  # 启用思考模式，提升回答质量
            "thinking_budget": 2048,  # 思考预算，合理设置
            "temperature": 0.7,
            "top_p": 0.9,  # 根据API文档添加
            "frequency_penalty": 0.0,  # 降低重复惩罚，让回答更自然
            "n": 1
        }
        
        # 增加超时时间到120秒，并添加连接超时
        logger.info(f"发送请求到硅基流动API，领域: {domain_names.get(domain, domain)}")
        response = requests.post(
            SILICONFLOW_API_URL, 
            headers=headers, 
            json=payload, 
            timeout=(10, 120)  # (连接超时, 读取超时) 秒
        )
        response.raise_for_status()
        
        result = response.json()
        
        # 根据API文档，响应结构为 choices[0].message.content
        # 对于支持 reasoning 的模型，还有 reasoning_content
        choices = result.get("choices", [])
        if not choices:
            return jsonify({"success": False, "error": "API返回空响应"}), 500
        
        message = choices[0].get("message", {})
        answer = message.get("content", "")
        reasoning_content = message.get("reasoning_content", "")  # 思考过程（如果有）
        
        # 如果有思考过程，可以合并显示
        if reasoning_content and answer:
            full_answer = f"{answer}\n\n【思考过程】\n{reasoning_content}"
        elif reasoning_content:
            full_answer = reasoning_content
        else:
            full_answer = answer
        
        if not full_answer:
            return jsonify({"success": False, "error": "AI未返回有效响应"}), 500
        
        # 记录token使用情况
        usage = result.get("usage", {})
        logger.info(f"{domain_names.get(domain, domain)}领域政策解读完成，使用token: {usage.get('total_tokens', 0)}")
        
        return jsonify({
            "success": True,
            "data": {
                "domain": domain,
                "domain_name": domain_names.get(domain, domain),
                "result": full_answer,
                "usage": usage
            }
        })
        
    except requests.exceptions.Timeout as e:
        logger.error(f"领域政策分析超时: {e}", exc_info=True)
        return jsonify({
            "success": False,
            "error": "请求超时，请稍后重试。如果问题持续，请尝试选择其他领域。"
        }), 504
    except requests.exceptions.RequestException as e:
        logger.error(f"领域政策分析网络错误: {e}", exc_info=True)
        return jsonify({
            "success": False,
            "error": f"网络请求失败: {str(e)}"
        }), 500
    except Exception as e:
        logger.error(f"领域政策分析失败: {e}", exc_info=True)
        return jsonify({
            "success": False,
            "error": f"分析失败: {str(e)}"
        }), 500


@app.route("/api/domain-policies/chat", methods=["POST"])
@login_required
def domain_policies_chat():
    """AI政策咨询对话接口"""
    try:
        data = request.get_json()
        question = data.get("question", "").strip()
        
        if not question:
            return jsonify({"success": False, "error": "问题不能为空"}), 400
        
        logger.info(f"收到政策咨询问题: {question[:50]}...")
        
        # 调用硅基流动API
        headers = {
            "Authorization": f"Bearer {SILICONFLOW_API_KEY}",
            "Content-Type": "application/json"
        }
        
        system_prompt = "你是一个专业的政策咨询助手。请基于你的知识库，回答用户关于政策的问题，提供准确、详细、易懂的政策解读和分析。"
        
        payload = {
            "model": SILICONFLOW_MODEL,
            "messages": [
                {
                    "role": "system",
                    "content": system_prompt
                },
                {
                    "role": "user",
                    "content": question
                }
            ],
            "stream": False,
            "max_tokens": 2048,
            "temperature": 0.7,
            "top_p": 0.9
        }
        
        logger.info(f"发送请求到硅基流动API")
        response = requests.post(
            SILICONFLOW_API_URL,
            headers=headers,
            json=payload,
            timeout=(10, 120)
        )
        response.raise_for_status()
        
        result = response.json()
        choices = result.get("choices", [])
        if not choices:
            return jsonify({"success": False, "error": "API返回空响应"}), 500
        
        message = choices[0].get("message", {})
        answer = message.get("content", "")
        
        if not answer:
            return jsonify({"success": False, "error": "AI未返回有效响应"}), 500
        
        logger.info(f"AI回答完成，长度: {len(answer)} 字符")
        
        return jsonify({
            "success": True,
            "data": {
                "answer": answer
            }
        })
    
    except requests.exceptions.Timeout:
        logger.error("硅基流动API调用超时")
        return jsonify({
            "success": False,
            "error": "请求超时，请稍后重试"
        }), 504
    
    except requests.exceptions.RequestException as e:
        logger.error(f"硅基流动API请求失败: {e}")
        return jsonify({
            "success": False,
            "error": f"网络请求失败: {str(e)}"
        }), 500
    
    except Exception as e:
        logger.error(f"政策咨询对话失败: {e}", exc_info=True)
        return jsonify({
            "success": False,
            "error": f"处理失败: {str(e)}"
        }), 500


if __name__ == "__main__":
    # 在本机运行：python webapp.py
    start_scheduler()
    app.run(host="0.0.0.0", port=8000, debug=True)


