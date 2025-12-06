# 智能舆情分析代理系统 (ZFW Anti)

## 📋 项目简介

**ZFW Anti** 是一个智能舆情分析代理系统，旨在自动化地从政府网站抓取新闻数据，并利用大语言模型（LLM）和 Dify 知识库进行深度分析和报告生成。该系统集成了数据采集、清洗、存储、知识库导入、智能分析以及可视化展示等功能，为用户提供一站式的舆情监控和智能解读解决方案。

### 核心特性

- 🕷️ **智能爬虫引擎**：支持多种政府网站的数据抓取，包括四川省政府网、人民数据等
- 📚 **Dify 知识库集成**：自动将抓取的数据导入 Dify 知识库，支持向量化和语义搜索
- 🤖 **AI 智能分析**：集成多个 Dify 工作流，实现政策解读、舆情分析、报告生成等功能
- 📊 **数据可视化**：提供多维度数据展示，包括区域舆情大屏、群众焦点分析等
- 📄 **报告生成**：自动生成 PDF 格式的分析报告
- 🔐 **用户认证**：完整的用户登录、注册和权限管理
- 📁 **文件处理**：支持 TXT 和 PDF 文件的文本提取和智能解读

## 🏗️ 系统架构

系统采用前后端分离的架构设计，主要包含以下核心模块：

```
┌─────────────────────────────────────────────────────────┐
│                    Web 前端界面 (Flask)                   │
│  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌──────────┐│
│  │ 任务管理  │  │ 知识库   │  │ 数据分析  │  │ 报告生成  ││
│  └──────────┘  └──────────┘  └──────────┘  └──────────┘│
└─────────────────────────────────────────────────────────┘
                            │
        ┌───────────────────┼───────────────────┐
        │                   │                   │
┌───────▼──────┐  ┌────────▼────────┐  ┌──────▼──────┐
│  爬虫引擎     │  │  Dify 客户端    │  │  数据存储    │
│  (Spider)    │  │  (DifyClient)   │  │  (JSON/CSV) │
└───────┬──────┘  └────────┬────────┘  └──────────────┘
        │                   │
        └───────────┬───────┘
                    │
        ┌───────────▼───────────┐
        │    Dify 平台          │
        │  (知识库 + 工作流)     │
        └───────────────────────┘
```

## 📦 技术栈

### 后端技术
- **Python 3.8+**
- **Flask** - Web 框架
- **Flask-Login** - 用户认证
- **BeautifulSoup4** - HTML 解析
- **lxml** - XML/HTML 处理
- **requests** - HTTP 请求
- **loguru** - 日志管理
- **reportlab** - PDF 生成
- **PyMuPDF (fitz)** - PDF 文本提取（可选）

### 前端技术
- **HTML5 + CSS3** - 页面结构
- **JavaScript (原生)** - 交互逻辑
- **响应式设计** - 适配不同屏幕

### 外部服务
- **Dify** - 知识库和工作流平台
- **SiliconFlow** - AI 模型服务（可选）

## 🚀 快速开始

### 环境要求

- Python 3.8 或更高版本
- Dify 账号及 API Key（用于知识库和工作流功能）
- 网络连接（用于访问目标网站和 Dify 服务）

### 安装步骤

1. **克隆项目**
   ```bash
   git clone <repository-url>
   cd "ZFW _cursor"
   ```

2. **创建虚拟环境（推荐）**
   ```bash
   python -m venv env
   # Windows
   env\Scripts\activate
   # Linux/Mac
   source env/bin/activate
   ```

3. **安装依赖**
   ```bash
   pip install -r requirements.txt
   ```

4. **安装可选依赖（PDF 处理）**
   ```bash
   pip install pymupdf  # 用于 PDF 文本提取
   ```

5. **配置 Dify**
   
   编辑 `data/dify_config.json`（首次运行会自动生成）：
   ```json
   {
     "base_url": "http://localhost/v1",
     "api_key": "your-dataset-api-key",
     "default_dataset_id": "",
     "default_document_id": ""
   }
   ```

6. **启动应用**
   ```bash
   python webapp.py
   ```

7. **访问系统**
   
   打开浏览器访问：`http://localhost:5000`

## 📖 功能模块详解

### 1. 数据生产流水线

#### 1.1 流水线概览 (`/`)
- 显示所有任务列表
- 最近执行记录
- 系统运行状态监控

#### 1.2 自动化爬虫 (`/task`)
- **任务管理**
  - 创建、编辑、删除爬虫任务
  - 配置目标 URL、抓取规则、频率等
  - 支持一次性或定时执行
  
- **支持的爬虫类型**
  - `SichuanGovSpider`：四川省政府网专用爬虫
  - `GenericRuleSpider`：通用规则爬虫（通过 CSS 选择器配置）
  - `PeopleDataSpider`：人民数据政策解读爬虫

- **数据输出**
  - CSV 格式：结构化数据
  - TXT 格式：纯文本数据
  - 自动保存到 `data/` 目录

#### 1.3 政策解读爬虫 (`/policy-crawler`)
- 专门用于爬取政策解读文章
- 支持指定日期或往前推 N 天
- 自动导入到 Dify 知识库
- 支持创建新知识库或使用现有知识库

### 2. 各领域政策解读

#### 2.1 领域政策解读 (`/domain-policies`)
- 使用 SiliconFlow AI 模型进行政策解读
- 支持多领域政策分析
- 实时生成解读内容

#### 2.2 向群众解读 (`/public-interpretation`)
- **文件上传**
  - 支持 TXT 和 PDF 格式
  - 单个文件最大 10MB
  - 支持多文件批量处理
  
- **文本提取**
  - TXT：自动检测编码（UTF-8、GBK、GB2312）
  - PDF：使用 PyMuPDF 提取文本内容
  
- **智能解读**
  - 调用 Dify 工作流进行文本解读
  - 生成通俗易懂的解读内容
  - 支持结果复制和导出

### 3. 智能分析工作流

#### 3.1 各地政企舆情 (`/dashboard/regional`)
- 区域舆情数据大屏
- 会议政策统计
- 可视化图表展示

#### 3.2 群众焦点 (`/public-focus`)
- 群众关注点分析
- 数据统计和可视化
- 支持实时更新
- 聊天式交互分析

#### 3.3 今日政策解读 (`/policy-interpretation`)
- 基于知识库的政策解读
- 使用 Dify 工作流生成解读
- 支持自定义解读要求

#### 3.4 报告生成 (`/report-gen`)
- 自动生成 PDF 报告
- 支持自定义标题和内容
- 报告管理（查看、下载、删除）

### 4. 成果管理

#### 4.1 知识库管理 (`/dataset`)
- **数据集操作**
  - 创建、更新、删除数据集
  - 查看数据集详情
  
- **文档管理**
  - 创建文档（文本方式）
  - 查看文档列表
  - 文档块（Segment）管理
  
- **数据导入**
  - 将爬取的数据自动导入知识库
  - 支持批量导入
  - 自动分段处理

#### 4.2 报告管理 (`/reports`)
- 查看所有生成的报告
- 下载 PDF 报告
- 删除报告

## 🔧 配置说明

### Dify 配置

系统使用多个 Dify API Key 用于不同功能：

```python
# 知识库 API Key（在 data/dify_config.json 中配置）
kb_config["api_key"]

# 工作流 API Keys（在 webapp.py 中配置）
WORKFLOW_API_KEY = "app-xxx"  # 通用工作流
CONFERENCE_WORKFLOW_API_KEY = "app-xxx"  # 会议政策工作流
POLICY_INTERPRETATION_API_KEY = "app-xxx"  # 政策解读工作流
PUBLIC_FOCUS_WORKFLOW_API_KEY = "app-xxx"  # 群众焦点工作流
PUBLIC_INTERPRETATION_WORKFLOW_API_KEY = "app-xxx"  # 向群众解读工作流
```

### 爬虫配置

在 `src/config.py` 中定义爬虫默认配置：

```python
class SpiderConfig:
    base_url: str = "https://www.sc.gov.cn"
    list_path: str = "/10462/13241/list"
    start_page: int = 1
    end_page: int | None = None
    request_timeout: int = 15
    sleep_between_requests: float = 1.0
    sleep_between_pages: float = 2.0
    user_agent: str = "..."
    custom_rules: dict | None = None
```

## 📁 目录结构

```
ZFW _cursor/
├── data/                      # 数据存储目录
│   ├── dify_config.json      # Dify 配置
│   ├── tasks.json            # 任务配置
│   ├── executions.json       # 执行记录
│   ├── sources.json          # 预置抓取源
│   ├── users.json            # 用户数据
│   ├── reports/              # PDF 报告
│   └── *.csv, *.txt          # 爬取结果
│
├── logs/                      # 日志目录
│   └── spider.log            # 爬虫日志
│
├── src/                       # 核心源码
│   ├── __init__.py
│   ├── spider.py             # 爬虫引擎
│   │   ├── BaseGovSpider     # 爬虫基类
│   │   ├── SichuanGovSpider  # 四川省政府网爬虫
│   │   ├── GenericRuleSpider # 通用规则爬虫
│   │   └── PeopleDataSpider  # 人民数据爬虫
│   ├── manager.py            # 爬虫管理器
│   ├── dify_client.py        # Dify API 客户端
│   ├── models.py             # 数据模型
│   ├── config.py             # 配置类
│   ├── auth.py               # 用户认证
│   ├── storage.py            # 数据存储
│   └── storage_txt.py        # 文本存储
│
├── templates/                 # Flask 模板
│   ├── base.html             # 基础模板
│   ├── index.html            # 首页
│   ├── login.html            # 登录页
│   ├── register.html         # 注册页
│   ├── task.html             # 任务管理
│   ├── dataset.html          # 知识库管理
│   ├── policy_crawler.html   # 政策解读爬虫
│   ├── public_interpretation.html  # 向群众解读
│   ├── policy_interpretation.html  # 今日政策解读
│   ├── public_focus.html     # 群众焦点
│   ├── regional_dashboard.html # 区域舆情
│   ├── domain_policies.html  # 领域政策解读
│   ├── report_gen.html       # 报告生成
│   └── reports.html          # 报告管理
│
├── static/                    # 静态资源
│   └── images/               # 图片资源
│
├── webapp.py                  # Web 应用主文件
├── requirements.txt           # 项目依赖
├── README.md                  # 项目文档
└── env/                       # 虚拟环境（可选）
```

## 🔌 API 接口

### 爬虫相关

- `POST /api/task/run/<int:task_id>` - 执行爬虫任务
- `GET /api/status` - 获取系统状态
- `POST /api/policy-crawler/crawl` - 执行政策解读爬虫

### 知识库相关

- `GET /api/dataset/list` - 获取数据集列表
- `POST /api/dataset/create` - 创建数据集
- `POST /api/dataset/<dataset_id>/document/create` - 创建文档
- `GET /api/dataset/<dataset_id>/documents` - 获取文档列表

### 工作流相关

- `POST /api/public-interpretation/process` - 处理文件并调用工作流
- `POST /api/policy-interpretation/analyze` - 政策解读分析
- `POST /api/public-focus/update` - 更新群众焦点数据

### 报告相关

- `POST /api/report/generate` - 生成报告
- `GET /api/reports` - 获取报告列表
- `GET /api/report/download/<filename>` - 下载报告
- `POST /api/report/delete/<filename>` - 删除报告

## 💻 开发指南

### 添加新的爬虫

1. 在 `src/spider.py` 中创建新的爬虫类，继承 `BaseGovSpider`
2. 实现必要的方法：
   - `_iter_list_pages()` - 遍历列表页
   - `_parse_list_page()` - 解析列表页
   - `_parse_detail_content()` - 解析详情页内容
   - `_parse_publish_date()` - 解析发布日期

示例：
```python
class MySpider(BaseGovSpider):
    BASE_URL = "https://example.com"
    LIST_URL = "https://example.com/news"
    
    def _iter_list_pages(self) -> Iterable[str]:
        yield self.LIST_URL
    
    def _parse_list_page(self, soup: BeautifulSoup) -> Iterable[tuple[str, str, str | None]]:
        # 解析逻辑
        pass
```

### 添加新的工作流

1. 在 `webapp.py` 中添加工作流客户端配置
2. 创建新的路由处理函数
3. 使用 `DifyClient.run_workflow()` 调用工作流

### 自定义样式

编辑 `templates/base.html` 中的 CSS 变量：
```css
:root {
  --primary-blue: #0066CC;
  --secondary-blue: #0050A0;
  --light-blue: #EDF4FA;
  /* ... */
}
```

## 🐛 常见问题

### 1. 爬虫无法获取内容

**可能原因：**
- 网站结构发生变化
- 需要登录或验证
- 内容通过 JavaScript 动态加载

**解决方案：**
- 检查目标网站的 HTML 结构
- 更新 CSS 选择器规则
- 考虑使用 Selenium 处理动态内容

### 2. Dify API 调用失败

**可能原因：**
- API Key 无效或过期
- Dify 服务未启动
- 网络连接问题

**解决方案：**
- 检查 `data/dify_config.json` 中的配置
- 确认 Dify 服务正常运行
- 检查网络连接

### 3. PDF 文件无法提取文本

**可能原因：**
- 未安装 PyMuPDF
- PDF 是扫描版（图片格式）

**解决方案：**
```bash
pip install pymupdf
```
对于扫描版 PDF，需要使用 OCR 技术。

### 4. 文件上传失败

**可能原因：**
- 文件格式不支持
- 文件大小超过限制
- 编码问题

**解决方案：**
- 确保文件格式为 `.txt` 或 `.pdf`
- 文件大小不超过 10MB
- TXT 文件使用 UTF-8 编码

## 📝 日志说明

系统使用 `loguru` 进行日志管理：

- **爬虫日志**：`logs/spider.log`
- **应用日志**：控制台输出
- **日志级别**：DEBUG、INFO、WARNING、ERROR

## 🔒 安全注意事项

1. **生产环境配置**
   - 修改 `app.secret_key` 为强随机字符串
   - 使用环境变量存储敏感信息（API Keys）
   - 启用 HTTPS

2. **用户认证**
   - 默认用户存储在 `data/users.json`
   - 生产环境建议使用数据库存储用户信息
   - 实现密码加密存储

3. **API 密钥保护**
   - 不要将 API Keys 提交到版本控制系统
   - 使用 `.gitignore` 排除配置文件
   - 定期轮换 API Keys

## 📄 许可证

本项目仅供学习和研究使用。

## 🤝 贡献

欢迎提交 Issue 和 Pull Request！

## 📧 联系方式

如有问题或建议，请通过 Issue 反馈。

---

**最后更新**：2025-12-06
