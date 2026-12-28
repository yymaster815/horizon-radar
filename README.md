# Horizon Radar

> **改编说明**：本项目基于开源项目 **[Thysrael/Horizon](https://github.com/Thysrael/Horizon)**（MIT License）改编，复用其成熟的多源采集器、跨源 URL 去重与网页正文提取能力，并针对「AI 个人助理操控」场景进行了彻底的架构重构。
>
> 📖 **新手入门 / 白话指令手册**：参见 [docs/GUIDE.md](docs/GUIDE.md)（含配置逐行注释、4 步真实示范与“人话 → AI 命令”速查表）。

---

## 核心设计思想：零 AI 内置的工程化 Reader

传统的 AI 新闻聚合工具通常把大模型“埋在爬虫流水线内部”——固定配置全量抓取，再逐条调用外部 LLM API 评分和摘要。

**`horizon-radar` 反其道而行之：**

1. **项目本身完全没有 AI / LLM 介入**：不依赖任何大模型 API Key，不包含 Prompt 模板，是一套纯粹、确定性、高速运行的工程化多源资料回收与过滤 **Reader** 底座。
2. **AI 在最上层作为“个人助理”来操控它**：通过结构化接口（**CLI `--json`** 或 **MCP Server**），由你正在使用的 AI 助手按需下达指令——决定本次盯什么方向、从哪些源抓取、临时搜什么关键词、按什么代码规则过滤，以及最终如何总结或归档。
3. **极大降低 Token 消耗（渐进式披露）**：
   - **Fetch Once, Filter Many**：每次抓取落盘为本地快照（`run_id`），AI 可以反复换条件用确定性代码过滤（关键词、正则、标签、热度、时间窗、`seen` 增量去重），**无需重复爬外网，也不消耗模型 Token**。
   - **先看极简目录，再按需读全文**：抓取与过滤默认只返回紧凑清单（`id` / 标题 / 来源 / 热度 / 评论数 / 200 字以内摘要 / 链接），几十条资料仅占约 2–3K Token；AI 挑出真正值得深看的少数条目后，再按 `id` 调用 `items --extract-fulltext` 拉取完整正文与评论，把 Token 全部留给最终的高质量总结或决策。

---

## 架构一览

```text
          ┌──────────────────────────────────────────────┐
          │      AI 个人助理 (Antigravity / Claude / …)   │
          └──────────────────────┬───────────────────────┘
                                 │ 下达搜索 / 过滤 / 选读 / 归档指令
          ┌──────────────────────▼───────────────────────┐
          │     双接口层 (共享同一内核，零重复业务逻辑)     │
          │  • CLI: `radar ... --json`                   │
          │  • MCP: `radar-mcp` (FastMCP / stdio)        │
          └──────────────────────┬───────────────────────┘
                                 │
┌────────────────────────────────▼────────────────────────────────┐
│                零 AI 核心工程引擎 (`radar_core/`)                 │
│                                                                 │
│  [源注册表 & 方向预设]          [动态多源采集器]                  │
│  config/sources.json           内存态动态装配 Horizon 抓取器      │
│  config/presets.json           (RSS / HN / TG / Google News /   │
│  支持持久化管理 & 单次临时覆盖    GDELT / X / GitHub / Reddit…)    │
│                                                                 │
│  [代码级确定性过滤器]           [快照缓存 & 增量状态]              │
│  关键词 / 正则 / 标签 / 热度     data/runs/<run_id>/ 快照缓存     │
│  时间窗 / URL去重 / 排序截断     data/state/seen.json 防重复      │
│                                                                 │
│  [按需全文提取]                [纯本地导出]                      │
│  trafilatura 仅拉选中条目正文    Raw Markdown / JSON（供 AI 分发） │
└─────────────────────────────────────────────────────────────────┘
```

---

## 快速开始

### 1. 安装依赖（Python 3.11.5+，推荐 `uv`）

在项目根目录执行：

```bash
uv sync
```

开发测试依赖：

```bash
uv sync --extra dev
uv run pytest
```

> 无需配置任何 LLM API Key。Hacker News、RSS/Atom、公开 Telegram 频道、Google News、GDELT 和本地 `trafilatura` 正文提取均**零凭证开箱即用**。如需抓取 X/Twitter（Apify）或高配额 GitHub，可参考 `.env.example` 配置可选数据源 Token。

---

## CLI 用法（严格区分「持久化修改」与「单次临时指令」）

所有命令均支持 `--json`，在 stdout 输出干净的结构化 JSON（日志走 stderr），方便 AI 助手与脚本直接解析。

### A. 永久持久化配置（改写 `config/sources.json` 与 `config/presets.json`）

```bash
# 查看 / 永久修改全局默认抓取时间窗口（默认 24 小时，优先级：--hours > 专题 hours > 全局 default_hours）
uv run radar config show
uv run radar config set-hours 24

# 查看已注册的源与方向预设
uv run radar sources list
uv run radar presets list

# 永久新增一个 RSS 源
uv run radar sources add \
  --id rss-anthropic \
  --name "Anthropic News" \
  --type rss \
  --url "https://www.anthropic.com/news/rss.xml" \
  --tags ai,ai-labs,official

# 永久启用 / 禁用 / 更新 / 删除源
uv run radar sources enable search-google-news
uv run radar sources disable rss-cnbc-finance
uv run radar sources update hn-top --params '{"min_score": 150}'
uv run radar sources remove rss-anthropic

# 永久保存一个方向预设（把源、标签、时间窗和默认过滤规则固化下来）
uv run radar presets save ai-agent-watch \
  --description "每日 AI Agent 与 MCP 动态" \
  --tags ai \
  --hours 24 \
  --search "AI agent OR MCP" \
  --search-engines google_news \
  --default-filter '{"exclude_keywords": ["融资"], "limit": 25}'
```

### B. 单次临时操控（绝不修改 `config/`，仅对本次生效）

```bash
# 1. 动态多源抓取 + 代码初筛（默认返回紧凑清单，自动缓存为 run_id）
uv run radar fetch \
  --preset ai-core \
  --search "AI agent OR MCP" \
  --hours 24 \
  --exclude "融资,A轮" \
  --only-unseen \
  --limit 20 \
  --json

# 仅做一次临时全网关键词搜索（不拉默认订阅源）
uv run radar fetch --search "DeepSeek OR Claude" --search-engines google_news,gdelt --hours 48 --json

# 临时附带一个未入库的 RSS 地址
uv run radar fetch --rss-url "https://simonwillison.net/atom/everything/" --hours 48 --json

# 2. 对同一次抓取快照换条件反复重筛（零网络请求）
uv run radar filter latest --include "agent,mcp" --min-score 100 --sort score --limit 10 --json

# 3. AI 挑出最值得看的两条，按需拉取完整正文与社区评论（必要时自动 trafilatura 抓原文）
uv run radar items latest --ids "hackernews:story:12345,rss:..." --extract-fulltext --json

# 4. 对任意网页链接按需提取干净正文
uv run radar extract "https://freenet.org/about/news/freenet-1-0/" --json

# 5. 标记已读（用于下次 --only-unseen 增量去重）
uv run radar seen mark latest --ids "hackernews:story:12345"

# 6. 导出纯原文到本地文件（Markdown / JSON），后续由 AI 决定写去 Notion / Obsidian / Drive / 飞书等任意地方
uv run radar export latest --format md -o data/exports/today.md
```

---

## 本地数据存在哪里？

所有抓取与导出产出**全部存在本地 `data/` 目录**（已在 `.gitignore` 中忽略，不会污染 Git 仓库，也可用 `--data-dir` 改到任意路径）：

```text
data/
├── runs/<run_id>/
│   ├── meta.json        # 本次抓取的元信息（时间窗、各源成功/失败明细）
│   └── items.json       # 本次抓回并去重后的完整原文与评论快照
├── exports/             # `radar export` 导出的纯原文 Markdown / JSON 文件
└── state/
    └── seen.json        # 已读记录（供 --only-unseen 增量去重）
```

> **设计边界**：`horizon-radar` 只负责把干净的原文与结构化数据落盘到本地；至于要总结后发邮件、传 Google Drive、写进 Obsidian/Notion 还是推飞书，全部交由上层 AI 助理按你的需要灵活处理。

---

## MCP Server 接入（`radar-mcp`）

`horizon-radar` 内置了基于 `FastMCP`（stdio）的轻量 MCP Server，与 CLI 共用同一套 `RadarService` 内核，暴露 10 个核心工具与 2 个只读资源（`radar://catalog`、`radar://runs`）：

| MCP 工具 | 用途 | 是否修改磁盘配置 |
| :--- | :--- | :---: |
| `radar_list_sources` | 查看所有可用源、方向预设及全局 `default_hours` | 否 |
| `radar_set_default_hours` | 永久修改全局默认抓取时间窗口（`default_hours`） | **是** |
| `radar_manage_source` | 永久新增 / 更新 / 启停 / 删除数据源 | **是** |
| `radar_manage_preset` | 永久保存 / 删除方向预设 | **是** |
| `radar_fetch` | 单次动态多源抓取 + 初筛（返回 `run_id` + 紧凑清单） | 否 |
| `radar_filter_run` | 对已缓存 `run_id` 换条件代码重筛（零网络请求） | 否 |
| `radar_get_items` | 按 `item_ids` 拉取选中条目的完整正文与评论（支持按需 `trafilatura`） | 否 |
| `radar_extract_url` | 按需提取任意 URL 正文 | 否 |
| `radar_mark_seen` | 记录已读状态用于增量去重 | 否（仅更新 `data/state/`） |
| `radar_export` | 导出纯原文 Markdown/JSON 到本地文件 | 否 |

在支持 MCP 的客户端（如 Claude Code、Cursor、Claude Desktop 等）中配置示例：

```json
{
  "mcpServers": {
    "horizon-radar": {
      "command": "uv",
      "args": [
        "--directory",
        "/path/to/horizon-radar",
        "run",
        "radar-mcp",
        "--workspace",
        "/path/to/horizon-radar"
      ]
    }
  }
}
```

---

## 隐私与安全设计

- **仓库不含任何个人隐私与密钥**：`.env` 与 `data/`（含抓取快照、导出文件、`seen.json`）均在 `.gitignore` 中忽略。
- **不绑定任何第三方云盘或外部推送账号**：所有数据默认仅保存在本地，后续去向完全由你与你的 AI 助理自主决定。

---

## 致谢与许可

- 本项目基于 **[Thysrael/Horizon](https://github.com/Thysrael/Horizon)** 改编，底层多源抓取器（`SourceCollector`）、跨源 URL 去重（`merge_cross_source_duplicates`）以及正文提取（`TrafilaturaExtractor`）均直接复用上游项目。
- License: **MIT**
