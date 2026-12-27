# Horizon Radar 使用与指令完全指南（白话版）

这篇文档用最直白的方式，带你从头串一遍：
1. **配置文件怎么写、每个字段啥意思**
2. **从你提需求 → AI 执行命令 → 拿到结果的完整真实示范**
3. **你平时怎么用“人话”指挥 AI，以及 AI 背后支持的所有命令速查**

---

## 一、先用 30 秒建立直觉

```mermaid
flowchart LR
    U["你 (说人话提需求)"] --> AI["AI 个人助理 (选命令 / 挑重点 / 写总结)"]
    AI -->|"CLI 或 MCP 工具调用"| R["horizon-radar (纯代码引擎，零 AI)"]
    R -->|"读配置"| C["config/sources.json (书架)\nconfig/presets.json (快捷专题)"]
    R -->|"并发抓原文"| W["HN / RSS / Telegram / Google News"]
    R -->|"只返极简目录 (省80% Token)"| AI
    AI -->|"按 ID 只拉 2~3 篇原文"| R
    AI -->|"整理总结 / 写入任意目标"| U
```

你只需要记住**两个配置文件**的比喻：
- **[config/sources.json](../config/sources.json) = 你的“书架”**：记录你收藏了哪些信息源（比如 Hacker News、OpenAI 博客、量子位）。放进书架不代表每次都要全读。
- **[config/presets.json](../config/presets.json) = 你的“专题快捷方式”**：把常用的「哪几本书 + 看最近几小时 + 默认怎么过滤」打包起个名字（例如 `ai-core`、`ai-agent-daily`），以后喊名字就能一键抓。

---

## 二、配置文件长什么样？（逐行白话翻译）

### 1. 书架与全局默认时间：`config/sources.json`

文件顶层的 `default_hours` 控制全局默认抓取时间窗口（默认 `24`，适合每天抓一次）；`sources` 里的每一项就是一个数据源：

```jsonc
{
  "version": 1,
  "default_hours": 24,             // 全局默认抓取时间窗口（小时），可通过 `radar config set-hours 24` 永久修改
  "sources": [
    {
      "id": "hn-top",              // 唯一编号（命令里都用这个短名指代它）
      "name": "Hacker News Top",   // 给人看的名字
      "type": "hackernews",        // 渠道类型：rss / hackernews / telegram / google_news / gdelt / twitter / github / reddit
      "enabled": true,             // true=默认启用；false=先存着但平时不抓
      "tags": ["community", "ai"], // 标签！用来按方向批量选源（比如一键抓所有带 "ai" 标签的源）
      "params": {                  // 这个渠道自己的专属参数
        "fetch_top_stories": 20,   // 最多抓前 20 条热门
        "min_score": 100           // 至少 100 赞才要
      }
    }
  ]
}
```

> **抓取时间窗口优先级（从高到低）**：`单次命令 --hours` ＞ `专题里的 hours` ＞ `全局 default_hours`。专题里不写 `hours` 时会自动继承全局 `default_hours`。

再看一个 RSS 源长什么样（更简单）：

```jsonc
{
  "id": "rss-openai",
  "name": "OpenAI News",
  "type": "rss",
  "enabled": true,
  "tags": ["ai", "ai-labs", "official", "en"],
  "params": {
    "url": "https://openai.com/news/rss.xml",
    "content_extractor": "trafilatura"   // 可选：抓取时顺手把网页全文也抽出来
  }
}
```

### 2. 专题快捷方式：`config/presets.json`

假如你想建一个叫 **`ai-agent-daily`** 的专题：“每天看过去 24 小时的 AI 源 + 动态搜 Google News 里的 AI Agent，同时**自动屏蔽融资/招聘八卦**，最多看 15 条”。写成配置就是这样：

```jsonc
{
  "version": 1,
  "presets": {
    "ai-agent-daily": {
      "description": "每天盯 AI Agent 与 MCP 动态，屏蔽融资八卦",
      "hours": 24,                                // 默认只看最近 24 小时
      "tags": ["ai"],                             // 自动勾选书架里所有带 "ai" 标签且启用的源
      "exclude_sources": ["x-ai-watch"],          // 从上面结果里剔除掉这个源
      "search_query": "AI agent OR MCP",          // 顺手去动态搜这个词（不用改 sources.json）
      "search_engines": ["google_news"],          // 动态搜用哪个引擎（免 Key：google_news / gdelt）
      "default_filter": {                         // 抓回来后，代码自动先筛一遍
        "include_keywords": [],                   // 留空=不限制必须含什么词；填了则必须命中
        "exclude_keywords": ["融资", "A轮", "招聘"], // 标题或正文出现这些词直接扔掉
        "only_unseen": true,                      // 自动跳过以前已经看过的旧条目
        "sort_by": "published_at",                // 排序方式：published_at / score / comments / source
        "sort_desc": true,                        // true=倒序（最新或最热排前面）
        "limit": 15                               // 最多给 AI 返回 15 条极简目录
      }
    }
  }
}
```

> **提示**：你不需要自己手写这些 JSON！直接对 AI 说“帮我建一个叫 `ai-agent-daily` 的专题，屏蔽融资和招聘”，AI 会调用 `radar presets save` 自动帮你写好并校验格式。

---

## 三、完整真实执行示范（4 步走完一次“抓 → 筛 → 读 → 存”）

下面用实测跑通的**真实命令与输出结构**，演示全过程怎么走。

### 第 1 步：AI 下令多源抓取，拿回“极简目录”

**你对 AI 说**：*“帮我抓过去 24 小时 `ai-core` 专题，顺便在 Google News 搜一下 `Claude OR OpenAI OR AI agent`，排除融资/IPO，先给我看看有哪些。”*

**AI 实际执行的命令**：
```bash
uv run radar fetch \
  --preset ai-core \
  --search "Claude OR OpenAI OR AI agent" \
  --hours 24 \
  --exclude "融资,A轮,IPO" \
  --limit 15 \
  --json
```
*(如果 AI 接的是 MCP，则调用 `radar_fetch(preset="ai-core", search_query="Claude OR OpenAI OR AI agent", hours=24, exclude_keywords=["融资","A轮","IPO"], limit=15)`，效果完全一样。)*

**程序背后干了什么**：
1. 约 10 秒内并发抓回多源内容（如 HN + RSS + Telegram + Google News 共 57 条）。
2. 把全部完整数据（约 **89 KB**）存进本地快照 `data/runs/<run_id>/`。
3. **只返回 15 条极简目录（约 17 KB，直接省掉 ~80% 的 Token）**，每条长这样：

```json
{
  "id": "hackernews:story:51062875",
  "source_id": "hn-top",
  "title": "Frontier AI arrives in laptop-sized open models approximately 11 months later",
  "url": "https://epoch.ai/...",
  "score": 1072,
  "comment_count": 5,
  "has_content": false,
  "seen": false,
  "snippet": ""
}
```

---

### 第 2 步：不满意？纯本地换条件重筛（~0.3 秒，零网络、零 Token）

**你追问 AI**：*“把刚才抓的里面，Hacker News 上超过 100 赞、有评论的按热度排前 5 条给我看。”*

**AI 实际执行的命令**（用 `latest` 指代刚才那次快照，**完全不会重爬外网**）：
```bash
uv run radar filter latest \
  --filter-types hackernews \
  --min-score 100 \
  --has-comments \
  --sort score \
  --limit 5 \
  --json
```
*(MCP 对应工具：`radar_filter_run`)*

---

### 第 3 步：AI 只挑最值钱的 2 篇，按需抓取网页全文

AI 扫完目录后只挑出最值得深读的少数条目，按 `id` 下令提取正文和评论：

```bash
uv run radar items latest \
  --ids "hackernews:story:51062875,hackernews:story:51061657" \
  --extract-fulltext \
  --json
```
*(MCP 对应工具：`radar_get_items`)*

- 只向选中的网页发请求抽回干净正文与社区评论，并自动回写进本地快照缓存（下次再读直接命中缓存）。
- 其他未选中的几十篇全文 AI 一个字都不用读，把全部 Token 留给最终总结。

---

### 第 4 步：标记已读 & 导出原文到本地

总结完后，标记已读避免明天重复，并按需把纯原文导出为本地文件（之后由 AI 自行决定存去 Notion、Obsidian、Drive 或其他任何地方）：

```bash
# 标记已读（记入 data/state/seen.json，下次加 --only-unseen 就会自动跳过）
uv run radar seen mark latest --ids "hackernews:story:51062875,hackernews:story:51061657" --json

# 把纯原文导出到本地 Markdown 文件（默认保存在 data/exports/ 下，也可用 -o 指定路径）
uv run radar export latest \
  --ids "hackernews:story:51062875,hackernews:story:51061657" \
  --format md \
  --json
```
*(MCP 对应工具：`radar_mark_seen`、`radar_export`)*

---

## 四、平时怎么用“人话”指挥 AI？（人话 → 命令对照表）

你平时**不需要背命令**，直接用自然语言跟 AI 说就行：

| 你对 AI 说的话 | 影响范围 | AI 会调用的 CLI 命令 | AI 会调用的 MCP 工具 |
| :--- | :---: | :--- | :--- |
| “看看我现在订阅了哪些源和专题？” | 只读 | `radar sources list --json`<br>`radar presets list --json` | `radar_list_sources` |
| “把默认抓取时间改成过去 12 小时（以后每次都这样）” | **永久写盘** | `radar config set-hours 12 --json` | `radar_set_default_hours(hours=12)` |
| “帮我永久加一个 Anthropic 官方 RSS” | **永久写盘** | `radar sources add --id rss-anthropic --name "Anthropic" --type rss --url "..." --tags ai,ai-labs` | `radar_manage_source(action="add", ...)` |
| “CNBC 财经我不想看了，永久关掉/删掉” | **永久写盘** | `radar sources disable rss-cnbc-finance`（或 `remove`） | `radar_manage_source(action="disable")` |
| “帮我固定建一个 `ai-agent` 专题，以后屏蔽融资八卦” | **永久写盘** | `radar presets save ai-agent --tags ai --search "AI agent" --default-filter '{"exclude_keywords":["融资"]}'` | `radar_manage_preset(action="save", ...)` |
| “临时搜一下过去 48 小时关于 DeepSeek 的新闻（别改配置）” | **仅本次** | `radar fetch --search "DeepSeek" --hours 48 --json` | `radar_fetch(search_query="DeepSeek", hours=48)` |
| “按 `ai-core` 抓今天的新东西，跳过以前看过的” | **仅本次** | `radar fetch --preset ai-core --only-unseen --limit 20 --json` | `radar_fetch(preset="ai-core", only_unseen=True)` |
| “从刚才抓的里面，只看中文源提到 Claude 的” | **仅本次（零联网）** | `radar filter latest --filter-tags cn --include "Claude" --json` | `radar_filter_run(tags=["cn"], include_keywords=["Claude"])` |
| “第 1 条和第 4 条抓全文给我总结” | **仅本次** | `radar items latest --ids "id1,id4" --extract-fulltext --json` | `radar_get_items(item_ids=[...], extract_fulltext=True)` |
| “顺手把这两个外部网页的正文也抽出来给我看” | **仅本次** | `radar extract "https://..." "https://..." --json` | `radar_extract_url(urls=[...])` |
| “把今天抓的原文导出成一份本地 Markdown” | **本地导出** | `radar export latest --format md -o data/exports/today.md --json` | `radar_export(fmt="md", ...)` |

---

## 五、AI 支持的全部指令与过滤参数速查表

### 1. 命令分组总览（CLI 与 MCP 一一对应）

| 分组 | CLI 命令 | MCP 工具 | 一句话作用 |
| :--- | :--- | :--- | :--- |
| **查目录** | `radar sources list` / `radar presets list` | `radar_list_sources` | 查看书架里的源、专题及全局默认时间 |
| **改默认时间（永久）** | `radar config show` / `radar config set-hours N` | `radar_set_default_hours` | 永久查看/修改全局 `default_hours` |
| **改源（永久）** | `radar sources add / update / enable / disable / remove` | `radar_manage_source` | 永久修改 `config/sources.json` |
| **改专题（永久）** | `radar presets save / remove` | `radar_manage_preset` | 永久修改 `config/presets.json` |
| **抓取（单次）** | `radar fetch` | `radar_fetch` | 动态选源/搜词并发抓取，存快照并返回极简目录 |
| **重筛（单次）** | `radar filter <run_id>` | `radar_filter_run` | 对已有快照纯本地换条件再过滤 |
| **看全文（按需）** | `radar items <run_id> --ids ...` | `radar_get_items` | 只取选中条目的完整正文和评论（可选抓网页全文） |
| **抽单链（按需）** | `radar extract <url>...` | `radar_extract_url` | 直接抽取任意网页链接的干净正文 |
| **已读状态** | `radar seen mark / stats / clear` | `radar_mark_seen` | 记录已看条目，防止下次重复出现 |
| **本地导出** | `radar export <run_id>` | `radar_export` | 导出纯原文 Markdown/JSON 到本地 `data/exports/` |
| **历史记录** | `radar runs list` | `radar://runs`（资源） | 查看本地缓存过的历次抓取快照 |

### 2. 过滤参数小抄（`radar fetch`、`radar filter`、`presets.json` 通用）

| 参数（CLI） | JSON / MCP 字段名 | 白话解释 | 例子 |
| :--- | :--- | :--- | :--- |
| `--include` | `include_keywords` | 必须包含这些词（默认命中任意一个即可） | `--include "MCP,Agent"` |
| `--keyword-match all` | `keyword_match: "all"` | 改成**必须同时包含**上面所有词 | `--include "Claude,Code" --keyword-match all` |
| `--exclude` | `exclude_keywords` | 只要出现这些词就直接扔掉 | `--exclude "融资,A轮,广告"` |
| `--regex` | `regex` | 正则表达式匹配（不区分大小写） | `--regex "gpt-?5\|claude 5"` |
| `--search-in-comments` | `search_in_comments` | 连社区评论区一起搜关键词 | `--include "benchmark" --search-in-comments` |
| `--filter-tags` | `tags` | 只留带指定标签的源 | `--filter-tags ai-labs,cn` |
| `--filter-types` | `source_types` | 只留指定渠道类型 | `--filter-types hackernews,rss` |
| `--min-score` | `min_score` | 最低点赞/热度分（适合 HN/Reddit） | `--min-score 150` |
| `--has-comments` | `has_comments: true` | 只留有社区讨论评论的条目 | `--has-comments` |
| `--only-unseen` | `only_unseen: true` | 跳过以前标记过已读的旧条目 | `--only-unseen` |
| `--sort` / `--asc` | `sort_by` / `sort_desc` | 按时间/热度/评论数/来源排序 | `--sort score` |
| `--limit` / `--offset` | `limit` / `offset` | 最多拿几条 / 翻页跳过前几条 | `--limit 10 --offset 10` |

> **关键原则记住这一句就够了**：
> - `sources` 和 `presets` 开头的命令 = **永久修改配置文件**；
> - `fetch / filter / items / extract / export` = **只管这一次，绝不动你的配置文件**。

---

## 六、可选增强：启用 X（Twitter）抓取（默认关闭，不强依赖）

默认启用的所有源均**零注册、零 Key、免费开箱即用**。如果你希望把 X 上喜欢的博主也纳入抓取，可以在 `x-ai-watch` 中任选以下两种免费/可选模式：

### 方式 1：Playwright + Cookie（0 费用，默认配置模式）

1. 安装可选依赖与无头浏览器（平时默认 `uv sync` 不会安装，保持轻量）：
   ```bash
   uv sync --extra twitter
   uv run playwright install chromium
   ```
2. 用浏览器登录 [x.com](https://x.com)（建议用小号），通过 Cookie 扩展导出 JSON，保存到本地 `data/x_cookies_1.json`（`data/` 已被 `.gitignore` 忽略，绝不会上传到 GitHub；支持放多个 `x_cookies_*.json` 自动轮询）。
3. 更新你想盯的博主列表并启用：
   ```bash
   uv run radar sources update x-ai-watch --params '{"users": ["karpathy", "simonw"]}'
   uv run radar sources enable x-ai-watch
   ```
   *(注：Playwright 模式只支持抓 `users` 博主主页，不支持 `keywords` 关键词搜索。)*

### 方式 2：Apify 模式（注册送 $5/月免费额度，支持关键词搜索）

如果想搜索 X 关键词或不想管理 Cookie，可注册 Apify 获取 `APIFY_TOKEN` 写入 `.env`，再切回 Apify 模式：
```bash
uv run radar sources update x-ai-watch --params '{"mode": "apify", "keywords": ["(\"AI agent\" OR MCP) min_faves:50"]}'
uv run radar sources enable x-ai-watch
```

