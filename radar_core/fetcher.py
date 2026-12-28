"""上游 Thysrael/Horizon 多源采集器的内存态动态适配层（全程零 LLM 调用）。

本模块将 horizon-radar 的动态选源列表组装为 Horizon 内存配置并并发抓取，
再把上游返回的内容统一转换为 NormalizedItem，同时复用上游的跨源 URL 去重能力。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup

from .models import (
    CommentItem,
    NormalizedItem,
    RunMeta,
    SourceEntry,
    SourceOutcomeSummary,
)

# 匹配文本中出现的 http/https 链接，以及识别 X / Twitter 主机名
HTTP_URL_PATTERN = re.compile(r"https?://[^\s<>'\"`]+", re.IGNORECASE)
EXCESSIVE_NEWLINES_PATTERN = re.compile(r"\n{3,}")
HTML_MEDIA_TYPES = {"text/html", "html", "xhtml", "application/xhtml+xml"}
X_HOSTNAMES = {
    "x.com",
    "www.x.com",
    "mobile.x.com",
    "twitter.com",
    "www.twitter.com",
    "mobile.twitter.com",
}
TRAILING_URL_PUNCTUATION = ".,;:!?)]}>\"'"


def convert_html_preserving_links(raw_value: object, media_type: object = "text/html") -> str:
    """将 RSS/Atom 的 HTML 片段转为纯文本，同时把 `<a href>` 超链接保留为 Markdown 链接。

    相比上游 Horizon 默认的纯文本清洗，本函数会在保留段落换行的基础上保留 `[锚文本](url)`，
    避免像 AINews、Techmeme 这类聚合源中的 X/Twitter 及一手文章外链在清洗阶段丢失。
    """
    if not isinstance(raw_value, str):
        return ""
    normalized_media_type = str(media_type).partition(";")[0].strip().lower()
    if normalized_media_type not in HTML_MEDIA_TYPES:
        return raw_value
    if "<" not in raw_value and "&" not in raw_value:
        return raw_value

    soup = BeautifulSoup(raw_value, "html.parser")

    # 将有效的 http/https 超链接替换为 Markdown 链接；跳过仅包裹图片的装饰性外链（如 CDN 图片链接）
    for anchor in soup.find_all("a"):
        href = (anchor.get("href") or "").strip()
        if not href.startswith(("http://", "https://")):
            continue
        anchor_text = " ".join(anchor.get_text().split())
        if not anchor_text:
            if anchor.find("img") is not None:
                anchor.replace_with("")
            else:
                anchor.replace_with(href)
        elif anchor_text == href:
            anchor.replace_with(href)
        else:
            safe_label = anchor_text.replace("[", "(").replace("]", ")")
            anchor.replace_with(f"[{safe_label}]({href})")

    # 保持与上游一致的段落、换行与表格分隔行为
    for line_break in soup.find_all("br"):
        line_break.replace_with("\n")
    for table_cell in soup.find_all(["td", "th"]):
        table_cell.append(" ")
    block_tags = ["p", "div", "li", "pre", "blockquote", "tr", "h1", "h2", "h3", "h4", "h5", "h6"]
    for block in soup.find_all(block_tags):
        block.insert(0, "\n")
        block.append("\n")

    cleaned_text = soup.get_text().replace("\xa0", " ")
    return EXCESSIVE_NEWLINES_PATTERN.sub("\n\n", cleaned_text).strip("\r\n")


def extract_http_links(*text_segments: str | None) -> list[str]:
    """从多个文本片段中提取并按出现顺序去重所有 http/https 链接。"""
    seen_urls: set[str] = set()
    extracted_urls: list[str] = []
    for segment in text_segments:
        if not segment:
            continue
        for raw_url in HTTP_URL_PATTERN.findall(segment):
            cleaned_url = raw_url.rstrip(TRAILING_URL_PUNCTUATION)
            if cleaned_url and cleaned_url not in seen_urls:
                seen_urls.add(cleaned_url)
                extracted_urls.append(cleaned_url)
    return extracted_urls


def filter_x_links(urls: list[str]) -> list[str]:
    """从链接列表中筛出指向 X / Twitter 具体内容或主页的链接（忽略裸域名页脚链接）。"""
    matched_x_links: list[str] = []
    for url in urls:
        parsed = urlsplit(url)
        hostname = (parsed.hostname or "").lower()
        if hostname in X_HOSTNAMES and parsed.path.strip("/"):
            matched_x_links.append(url)
    return matched_x_links


def create_link_preserving_collector(horizon_config: Any, stderr_console: Any, icons: dict[str, str]) -> Any:
    """构建保留 RSS 内嵌超链接的 SourceCollector 子类（不修改上游包文件）。"""
    from src.extractors import ExtractorRegistry
    from src.scrapers.collector import SourceCollector
    from src.scrapers.rss import RSSScraper

    def extract_entry_field_with_links(entry: dict[str, Any], field_name: str) -> str:
        field_detail = entry.get(f"{field_name}_detail")
        media_type = field_detail.get("type") if isinstance(field_detail, dict) else None
        return convert_html_preserving_links(entry.get(field_name), media_type)

    class LinkPreservingRSSScraper(RSSScraper):
        """继承上游 RSSScraper，仅覆写正文提取阶段以保留 HTML `<a href>` 超链接。"""

        def _extract_content(self, entry: dict[str, Any]) -> str:
            raw_content_parts = entry.get("content", [])
            if not isinstance(raw_content_parts, (list, tuple)):
                raw_content_parts = []

            candidate_bodies: list[str] = []
            for content_part in raw_content_parts:
                if not isinstance(content_part, dict):
                    continue
                raw_media_type = content_part.get("type", "")
                if not isinstance(raw_media_type, str):
                    continue
                media_type = raw_media_type.split(";", 1)[0].strip().lower()
                if media_type and not (
                    media_type.startswith("text/") or media_type in HTML_MEDIA_TYPES
                ):
                    continue
                candidate_bodies.append(
                    convert_html_preserving_links(content_part.get("value"), media_type)
                )

            candidate_bodies.append(extract_entry_field_with_links(entry, "summary"))
            if entry.get("description") != entry.get("summary"):
                candidate_bodies.append(extract_entry_field_with_links(entry, "description"))

            return max(
                (body for body in candidate_bodies if body.strip()),
                key=len,
                default="",
            )

    class RadarSourceCollector(SourceCollector):
        """仅将 RSS 采集器替换为 LinkPreservingRSSScraper，其余渠道完全沿用上游实现。"""

        def _scrapers(self, client: httpx.AsyncClient):
            for source_label, scraper in super()._scrapers(client):
                if isinstance(scraper, RSSScraper):
                    rss_sources = getattr(self.config.sources, "rss", [])
                    yield (
                        source_label,
                        LinkPreservingRSSScraper(
                            rss_sources,
                            client,
                            ExtractorRegistry(self.config.extractors),
                        ),
                    )
                else:
                    yield source_label, scraper

    return RadarSourceCollector(horizon_config, stderr_console, icons)


def ensure_horizon_importable(horizon_path: str | None = None) -> None:
    """可选将本地 Horizon 仓库路径插入 sys.path，便于本地联调上游采集器代码。"""
    candidate_path = horizon_path or os.environ.get("HORIZON_PATH")
    if candidate_path:
        resolved_dir = Path(candidate_path).expanduser().resolve()
        if not resolved_dir.is_dir():
            raise FileNotFoundError(f"HORIZON_PATH does not exist: {resolved_dir}")
        if str(resolved_dir) not in sys.path:
            sys.path.insert(0, str(resolved_dir))


def create_adhoc_rss_source(rss_url: str) -> SourceEntry:
    """为单次临时传入的 RSS 链接构造一个临时 SourceEntry（不写入配置文件）。"""
    url_hash = hashlib.sha256(rss_url.encode("utf-8")).hexdigest()[:8]
    return SourceEntry(
        id=f"adhoc-rss-{url_hash}",
        name=rss_url,
        type="rss",
        enabled=True,
        tags=["adhoc", "rss"],
        params={"url": rss_url},
    )


def create_adhoc_search_source(
    search_engine: str,
    query: str,
    *,
    language: str,
    country: str,
    max_results: int,
) -> SourceEntry:
    """为单次临时关键词搜索构造对应的临时 SourceEntry（支持 Google News / GDELT / X）。"""
    if search_engine == "google_news":
        return SourceEntry(
            id="adhoc-google-news",
            name=f"Google News ({query})",
            type="google_news",
            enabled=True,
            tags=["adhoc", "search", "google_news"],
            params={
                "query": query,
                "language": language,
                "country": country,
                "max_results": max_results,
            },
        )
    if search_engine == "gdelt":
        return SourceEntry(
            id="adhoc-gdelt",
            name=f"GDELT ({query})",
            type="gdelt",
            enabled=True,
            tags=["adhoc", "search", "gdelt"],
            params={
                "query": query,
                "mode": "ArtList",
                "max_records": max_results,
            },
        )
    if search_engine == "twitter":
        return SourceEntry(
            id="adhoc-twitter",
            name=f"X Search ({query})",
            type="twitter",
            enabled=True,
            tags=["adhoc", "search", "x"],
            params={
                "mode": "apify",
                "users": [],
                "keywords": [query],
                "fetch_limit": min(max_results, 50),
            },
        )
    raise ValueError(f"Unsupported dynamic search engine: {search_engine!r}")


def build_horizon_config(
    sources: list[SourceEntry],
    *,
    hours: int,
    adhoc_rss_urls: list[str] | None = None,
    search_query: str | None = None,
    search_engines: list[str] | None = None,
    search_language: str = "en",
    search_country: str = "US",
    search_max_results: int = 30,
) -> tuple[Any, list[SourceEntry], dict[str, SourceEntry]]:
    """根据本次选中的源列表动态装配内存态 Horizon Config。

    返回三元组：
        - horizon_config: 可直接交给 SourceCollector 并发执行的内存配置对象
        - overflow_entries: 上游 Horizon 仅提供单槽位的渠道（如多个 Google News 搜索）溢出后的附加源
        - source_lookup_by_id: 源 ID 到 SourceEntry 的映射表，用于抓回结果后还原标签与来源名
    """
    from src.models import (
        AIConfig,
        AIProvider,
        CollectionConfig,
        Config,
        GDELTConfig,
        GitHubSourceConfig,
        GoogleNewsConfig,
        HackerNewsConfig,
        OpenBBConfig,
        OpenBBWatchlist,
        RedditConfig,
        RedditSubredditConfig,
        RedditUserConfig,
        RSSSourceConfig,
        SourcesConfig,
        TelegramChannelConfig,
        TelegramConfig,
        TwitterConfig,
    )

    effective_sources: list[SourceEntry] = list(sources)

    # 追加本次临时传入的 RSS 链接
    for raw_url in adhoc_rss_urls or []:
        cleaned_url = raw_url.strip()
        if cleaned_url:
            effective_sources.append(create_adhoc_rss_source(cleaned_url))

    # 追加本次临时关键词搜索任务
    if search_query and search_query.strip():
        cleaned_query = search_query.strip()
        for search_engine in search_engines or ["google_news"]:
            effective_sources.append(
                create_adhoc_search_source(
                    search_engine,
                    cleaned_query,
                    language=search_language,
                    country=search_country,
                    max_results=search_max_results,
                )
            )

    source_lookup_by_id: dict[str, SourceEntry] = {
        entry.id: entry for entry in effective_sources
    }

    # 支持多实例列表的渠道容器
    rss_configs: list[RSSSourceConfig] = []
    github_configs: list[GitHubSourceConfig] = []
    telegram_channels: list[TelegramChannelConfig] = []
    reddit_subreddits: list[RedditSubredditConfig] = []
    reddit_users: list[RedditUserConfig] = []
    reddit_comment_limit = 5
    openbb_watchlists: list[OpenBBWatchlist] = []
    openbb_fetch_filings = False

    # 上游 Horizon 仅支持单槽位的渠道；若同一次抓取存在多个同类源，多出的条目会放入 overflow_entries 并发补抓
    hackernews_config = HackerNewsConfig(enabled=False)
    google_news_config: GoogleNewsConfig | None = None
    gdelt_config: GDELTConfig | None = None
    twitter_config: TwitterConfig | None = None
    overflow_entries: list[SourceEntry] = []

    for entry in effective_sources:
        source_params = dict(entry.params)

        # 说明：把 entry.id 写入 Horizon 的 category 字段，便于抓取完成后精准映射回原始 SourceEntry
        if entry.type == "rss":
            rss_configs.append(
                RSSSourceConfig(
                    name=entry.name,
                    url=source_params["url"],
                    enabled=True,
                    category=entry.id,
                    content_extractor=source_params.get("content_extractor"),
                )
            )
        elif entry.type == "hackernews":
            if not hackernews_config.enabled:
                hackernews_config = HackerNewsConfig(
                    enabled=True,
                    fetch_top_stories=int(source_params.get("fetch_top_stories", 20)),
                    min_score=int(source_params.get("min_score", 100)),
                    category=entry.id,
                )
            else:
                overflow_entries.append(entry)
        elif entry.type == "telegram":
            telegram_channels.append(
                TelegramChannelConfig(
                    channel=source_params["channel"],
                    enabled=True,
                    fetch_limit=int(source_params.get("fetch_limit", 20)),
                    category=entry.id,
                )
            )
        elif entry.type == "github":
            github_configs.append(
                GitHubSourceConfig(
                    type=source_params.get("type", "repo_releases"),
                    username=source_params.get("username"),
                    owner=source_params.get("owner"),
                    repo=source_params.get("repo"),
                    since=source_params.get("since"),
                    language=source_params.get("language"),
                    spoken_language=source_params.get("spoken_language"),
                    enabled=True,
                    category=entry.id,
                )
            )
        elif entry.type == "reddit":
            if "fetch_comments" in source_params:
                reddit_comment_limit = int(source_params["fetch_comments"])
            if source_params.get("subreddit"):
                reddit_subreddits.append(
                    RedditSubredditConfig(
                        subreddit=source_params["subreddit"],
                        enabled=True,
                        sort=source_params.get("sort", "hot"),
                        time_filter=source_params.get("time_filter", "day"),
                        fetch_limit=int(source_params.get("fetch_limit", 15)),
                        min_score=int(source_params.get("min_score", 50)),
                        category=entry.id,
                    )
                )
            elif source_params.get("username"):
                reddit_users.append(
                    RedditUserConfig(
                        username=source_params["username"],
                        enabled=True,
                        sort=source_params.get("sort", "new"),
                        fetch_limit=int(source_params.get("fetch_limit", 10)),
                        category=entry.id,
                    )
                )
        elif entry.type == "google_news":
            built_google_news = GoogleNewsConfig(
                enabled=True,
                query=source_params.get("query", ""),
                language=source_params.get("language", "en"),
                country=source_params.get("country", "US"),
                ceid=source_params.get("ceid"),
                max_results=int(source_params.get("max_results", 30)),
                category=entry.id,
            )
            if google_news_config is None:
                google_news_config = built_google_news
            else:
                overflow_entries.append(entry)
        elif entry.type == "gdelt":
            built_gdelt = GDELTConfig(
                enabled=True,
                query=source_params.get("query", ""),
                mode=source_params.get("mode", "ArtList"),
                max_records=int(source_params.get("max_records", 30)),
                timespan=source_params.get("timespan"),
                language=source_params.get("language"),
                country=source_params.get("country"),
                category=entry.id,
            )
            if gdelt_config is None:
                gdelt_config = built_gdelt
            else:
                overflow_entries.append(entry)
        elif entry.type == "twitter":
            built_twitter = TwitterConfig(
                enabled=True,
                mode="apify",
                users=list(source_params.get("users", [])),
                keywords=list(source_params.get("keywords", [])),
                fetch_limit=int(source_params.get("fetch_limit", 10)),
                category=entry.id,
                fetch_reply_text=bool(source_params.get("fetch_reply_text", False)),
                max_replies_per_tweet=int(source_params.get("max_replies_per_tweet", 3)),
                max_tweets_to_expand=int(source_params.get("max_tweets_to_expand", 10)),
                reply_min_likes=int(source_params.get("reply_min_likes", 0)),
                apify_token_env=source_params.get("apify_token_env", "APIFY_TOKEN"),
                actor_id=source_params.get("actor_id", "altimis~scweet"),
            )
            if twitter_config is None:
                twitter_config = built_twitter
            else:
                overflow_entries.append(entry)
        elif entry.type == "openbb":
            if source_params.get("fetch_filings"):
                openbb_fetch_filings = True
            openbb_watchlists.append(
                OpenBBWatchlist(
                    name=entry.name,
                    symbols=list(source_params.get("symbols", [])),
                    enabled=True,
                    provider=source_params.get("provider", "yfinance"),
                    fetch_limit=int(source_params.get("fetch_limit", 20)),
                    category=entry.id,
                )
            )

    sources_config = SourcesConfig(
        github=github_configs,
        hackernews=hackernews_config,
        rss=rss_configs,
        reddit=RedditConfig(
            enabled=bool(reddit_subreddits or reddit_users),
            subreddits=reddit_subreddits,
            users=reddit_users,
            fetch_comments=reddit_comment_limit,
        ),
        telegram=TelegramConfig(
            enabled=bool(telegram_channels),
            channels=telegram_channels,
        ),
        twitter=twitter_config,
        openbb=OpenBBConfig(
            enabled=bool(openbb_watchlists),
            watchlists=openbb_watchlists,
            fetch_filings=openbb_fetch_filings,
        )
        if openbb_watchlists
        else None,
        gdelt=gdelt_config,
        google_news=google_news_config,
    )

    # 上游 Horizon 的 Config 模型要求必须提供 ai 字段，这里仅填充占位对象；本项目绝不调用任何 LLM
    placeholder_ai_config = AIConfig(provider=AIProvider.OLLAMA, model="unused", api_key_env="")
    horizon_config = Config(
        ai=placeholder_ai_config,
        sources=sources_config,
        collection=CollectionConfig(time_window_hours=hours),
    )
    return horizon_config, overflow_entries, source_lookup_by_id


def normalize_horizon_item(
    raw_item: Any,
    source_lookup_by_id: dict[str, SourceEntry],
) -> NormalizedItem:
    """将上游 Horizon 的 ContentItem 转换为本项目的 NormalizedItem，并还原所属源标签。"""
    item_metadata = dict(raw_item.metadata or {})
    source_type = (
        raw_item.source_type.value
        if hasattr(raw_item.source_type, "value")
        else str(raw_item.source_type)
    )

    # 优先通过组装阶段注入的 category（即 source.id）精准找回对应 SourceEntry
    injected_source_id = str(item_metadata.get("category") or "").strip().lower()
    matched_source = source_lookup_by_id.get(injected_source_id)

    # 若上游采集器未透传 category，则依次按 feed_name、channel 或同类型唯一源兜底匹配
    if matched_source is None:
        feed_name = item_metadata.get("feed_name")
        telegram_channel = item_metadata.get("channel")
        for candidate_source in source_lookup_by_id.values():
            if candidate_source.type != source_type:
                continue
            if feed_name and candidate_source.name == feed_name:
                matched_source = candidate_source
                break
            if telegram_channel and candidate_source.params.get("channel") == telegram_channel:
                matched_source = candidate_source
                break

        if matched_source is None:
            same_type_sources = [
                candidate
                for candidate in source_lookup_by_id.values()
                if candidate.type == source_type
            ]
            if len(same_type_sources) == 1:
                matched_source = same_type_sources[0]

    if matched_source is not None:
        resolved_source_id = matched_source.id
        resolved_source_name = matched_source.name
        resolved_tags = list(matched_source.tags)
    else:
        resolved_source_id = injected_source_id or source_type
        resolved_source_name = str(
            item_metadata.get("feed_name")
            or item_metadata.get("channel")
            or item_metadata.get("source_name")
            or source_type
        )
        resolved_tags = [source_type]

    normalized_comments = [
        CommentItem(
            author=comment.author,
            text=comment.text,
            score=comment.score,
            replies=comment.replies,
        )
        for comment in (raw_item.comments or [])
    ]

    raw_score_value = item_metadata.get("score")
    normalized_score = (
        int(raw_score_value)
        if isinstance(raw_score_value, (int, float)) and not isinstance(raw_score_value, bool)
        else None
    )

    # 统一提取条目主链接、正文及评论中的所有外链与 X/Twitter 链接，便于后续筛选或浏览器直开
    item_url = str(raw_item.url)
    comment_texts = [comment.text for comment in normalized_comments if comment.text]
    extracted_links = extract_http_links(item_url, raw_item.content, *comment_texts)
    extracted_x_links = filter_x_links(extracted_links)
    if extracted_links:
        item_metadata["links"] = extracted_links
    if extracted_x_links:
        item_metadata["x_links"] = extracted_x_links

    return NormalizedItem(
        id=raw_item.id,
        source_id=resolved_source_id,
        source_name=resolved_source_name,
        source_type=source_type,
        tags=resolved_tags,
        title=raw_item.title,
        url=item_url,
        author=raw_item.author,
        published_at=raw_item.published_at,
        fetched_at=raw_item.fetched_at,
        score=normalized_score,
        content=raw_item.content,
        comments=normalized_comments,
        comment_count=len(normalized_comments),
        metadata=item_metadata,
    )


async def fetch_overflow_source(
    entry: SourceEntry,
    since: datetime,
    http_client: httpx.AsyncClient,
) -> tuple[SourceOutcomeSummary, list[Any]]:
    """单独执行溢出单槽位的附加数据源（例如一次同时跑多个 Google News 或 GDELT 查询）。"""
    from src.models import GDELTConfig, GoogleNewsConfig, HackerNewsConfig, TwitterConfig
    from src.scrapers.gdelt import GDELTScraper
    from src.scrapers.google_news import GoogleNewsScraper
    from src.scrapers.hackernews import HackerNewsScraper
    from src.scrapers.twitter import TwitterScraper

    source_params = dict(entry.params)
    try:
        if entry.type == "google_news":
            scraper = GoogleNewsScraper(
                GoogleNewsConfig(
                    enabled=True,
                    query=source_params.get("query", ""),
                    language=source_params.get("language", "en"),
                    country=source_params.get("country", "US"),
                    ceid=source_params.get("ceid"),
                    max_results=int(source_params.get("max_results", 30)),
                    category=entry.id,
                ),
                http_client,
            )
        elif entry.type == "gdelt":
            scraper = GDELTScraper(
                GDELTConfig(
                    enabled=True,
                    query=source_params.get("query", ""),
                    mode=source_params.get("mode", "ArtList"),
                    max_records=int(source_params.get("max_records", 30)),
                    timespan=source_params.get("timespan"),
                    language=source_params.get("language"),
                    country=source_params.get("country"),
                    category=entry.id,
                ),
                http_client,
            )
        elif entry.type == "hackernews":
            scraper = HackerNewsScraper(
                HackerNewsConfig(
                    enabled=True,
                    fetch_top_stories=int(source_params.get("fetch_top_stories", 20)),
                    min_score=int(source_params.get("min_score", 100)),
                    category=entry.id,
                ),
                http_client,
            )
        elif entry.type == "twitter":
            twitter_config = TwitterConfig(
                enabled=True,
                mode="apify",
                users=list(source_params.get("users", [])),
                keywords=list(source_params.get("keywords", [])),
                fetch_limit=int(source_params.get("fetch_limit", 10)),
                category=entry.id,
            )
            scraper = TwitterScraper(twitter_config, http_client)
        else:
            return (
                SourceOutcomeSummary(
                    source=entry.id,
                    status="failure",
                    item_count=0,
                    error=f"Unsupported extra source type: {entry.type}",
                ),
                [],
            )

        scraper_result = await scraper.fetch(since)
        failure_summary = (
            "; ".join(f"{name}: {reason}" for name, reason in scraper_result.failures.items())
            or None
        )
        return (
            SourceOutcomeSummary(
                source=entry.name,
                status=scraper_result.status,
                item_count=len(scraper_result.items),
                error=failure_summary,
                failures=dict(scraper_result.failures),
            ),
            list(scraper_result.items),
        )
    except Exception as exc:
        return (
            SourceOutcomeSummary(
                source=entry.name,
                status="failure",
                item_count=0,
                error=f"{type(exc).__name__}: {exc}",
            ),
            [],
        )


async def fetch_from_horizon(
    *,
    sources: list[SourceEntry],
    hours: int,
    preset: str | None = None,
    adhoc_rss_urls: list[str] | None = None,
    search_query: str | None = None,
    search_engines: list[str] | None = None,
    search_language: str = "en",
    search_country: str = "US",
    search_max_results: int = 30,
    horizon_path: str | None = None,
    quiet: bool = False,
) -> tuple[RunMeta, list[NormalizedItem]]:
    """并发运行所有选中渠道的采集器，完成跨源 URL 去重并返回运行元信息与标准化条目。"""
    ensure_horizon_importable(horizon_path)

    from dotenv import load_dotenv
    from rich.console import Console
    from src.cli.icons import get_icons
    from src.processing.deduplication import merge_cross_source_duplicates

    # 加载本地 .env（仅用于可选第三方数据源 Token，如 GitHub 高配额 Token）
    load_dotenv()

    horizon_config, overflow_entries, source_lookup_by_id = build_horizon_config(
        sources,
        hours=hours,
        adhoc_rss_urls=adhoc_rss_urls,
        search_query=search_query,
        search_engines=search_engines,
        search_language=search_language,
        search_country=search_country,
        search_max_results=search_max_results,
    )

    fetched_at_utc = datetime.now(timezone.utc)
    window_since_utc = fetched_at_utc - timedelta(hours=hours)
    run_id = fetched_at_utc.strftime("run_%Y%m%d_%H%M%S_%f")[:24]

    # 所有采集进度日志一律走 stderr，确保 CLI `--json` 模式下 stdout 始终是纯净 JSON
    stderr_console = Console(stderr=True, quiet=quiet)
    collector = create_link_preserving_collector(horizon_config, stderr_console, get_icons("emoji"))
    collection_report = await collector.fetch(window_since_utc)

    outcome_summaries: list[SourceOutcomeSummary] = [
        SourceOutcomeSummary(
            source=outcome.source_name,
            status=outcome.status,
            item_count=len(outcome.items),
            error=outcome.error,
            failures=dict(outcome.failures),
        )
        for outcome in collection_report.outcomes
    ]
    collected_raw_items: list[Any] = list(collection_report.items)

    # 若存在溢出单槽位的附加源，再并发补抓并合并结果
    if overflow_entries:
        async with httpx.AsyncClient(timeout=30.0) as http_client:
            overflow_results = await asyncio.gather(
                *(
                    fetch_overflow_source(entry, window_since_utc, http_client)
                    for entry in overflow_entries
                )
            )
        for overflow_outcome, overflow_items in overflow_results:
            outcome_summaries.append(overflow_outcome)
            collected_raw_items.extend(overflow_items)

    # 复用 Horizon 跨源 URL 去重，再转换为统一的 NormalizedItem
    deduplicated_raw_items = merge_cross_source_duplicates(collected_raw_items)
    normalized_items = [
        normalize_horizon_item(raw_item, source_lookup_by_id)
        for raw_item in deduplicated_raw_items
    ]

    # 汇总本次抓取的整体状态
    if not outcome_summaries:
        overall_status = "not_attempted"
    elif all(outcome.status == "failure" for outcome in outcome_summaries):
        overall_status = "failure"
    elif any(outcome.status in {"failure", "partial_failure"} for outcome in outcome_summaries):
        overall_status = "partial_failure"
    else:
        overall_status = "success"

    run_meta = RunMeta(
        run_id=run_id,
        fetched_at=fetched_at_utc,
        since=window_since_utc,
        window_hours=hours,
        status=overall_status,
        preset=preset,
        selected_sources=list(source_lookup_by_id.keys()),
        search_query=search_query,
        raw_before_merge=len(collected_raw_items),
        deduped_count=len(normalized_items),
        outcomes=outcome_summaries,
    )
    return run_meta, normalized_items
