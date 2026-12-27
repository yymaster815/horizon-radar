"""Dynamic in-memory adapter over Thysrael/Horizon's scrapers (zero LLM calls)."""

from __future__ import annotations

import asyncio
import hashlib
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from .models import (
    CommentItem,
    NormalizedItem,
    RunMeta,
    SourceEntry,
    SourceOutcomeSummary,
)


def ensure_horizon_importable(horizon_path: str | None = None) -> None:
    """Optionally prepend a local Thysrael/Horizon checkout to sys.path."""
    candidate = horizon_path or os.environ.get("HORIZON_PATH")
    if candidate:
        resolved = Path(candidate).expanduser().resolve()
        if not resolved.is_dir():
            raise FileNotFoundError(f"HORIZON_PATH does not exist: {resolved}")
        if str(resolved) not in sys.path:
            sys.path.insert(0, str(resolved))


def _make_adhoc_rss_entry(url: str) -> SourceEntry:
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:8]
    return SourceEntry(
        id=f"adhoc-rss-{digest}",
        name=url,
        type="rss",
        enabled=True,
        tags=["adhoc", "rss"],
        params={"url": url},
    )


def _make_adhoc_search_entry(
    engine: str,
    query: str,
    *,
    language: str,
    country: str,
    max_results: int,
) -> SourceEntry:
    if engine == "google_news":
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
    if engine == "gdelt":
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
    if engine == "twitter":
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
    raise ValueError(f"Unsupported dynamic search engine: {engine!r}")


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
    """Build an in-memory Horizon Config containing ONLY the selected runtime sources.

    Returns:
        (horizon_config, extra_single_slot_entries, source_lookup_by_id)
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

    effective_entries: list[SourceEntry] = list(sources)

    for url in adhoc_rss_urls or []:
        cleaned = url.strip()
        if cleaned:
            effective_entries.append(_make_adhoc_rss_entry(cleaned))

    if search_query and search_query.strip():
        q = search_query.strip()
        for engine in search_engines or ["google_news"]:
            effective_entries.append(
                _make_adhoc_search_entry(
                    engine,
                    q,
                    language=search_language,
                    country=search_country,
                    max_results=search_max_results,
                )
            )

    source_lookup: dict[str, SourceEntry] = {entry.id: entry for entry in effective_entries}

    rss_list: list[RSSSourceConfig] = []
    github_list: list[GitHubSourceConfig] = []
    telegram_channels: list[TelegramChannelConfig] = []
    reddit_subreddits: list[RedditSubredditConfig] = []
    reddit_users: list[RedditUserConfig] = []
    reddit_comments = 5
    openbb_watchlists: list[OpenBBWatchlist] = []
    openbb_fetch_filings = False

    hn_cfg = HackerNewsConfig(enabled=False)
    gn_cfg: GoogleNewsConfig | None = None
    gdelt_cfg: GDELTConfig | None = None
    twitter_cfg: TwitterConfig | None = None

    extra_entries: list[SourceEntry] = []

    for entry in effective_entries:
        p = dict(entry.params)
        if entry.type == "rss":
            rss_list.append(
                RSSSourceConfig(
                    name=entry.name,
                    url=p["url"],
                    enabled=True,
                    category=entry.id,
                    content_extractor=p.get("content_extractor"),
                )
            )
        elif entry.type == "hackernews":
            if not hn_cfg.enabled:
                hn_cfg = HackerNewsConfig(
                    enabled=True,
                    fetch_top_stories=int(p.get("fetch_top_stories", 20)),
                    min_score=int(p.get("min_score", 100)),
                    category=entry.id,
                )
            else:
                extra_entries.append(entry)
        elif entry.type == "telegram":
            telegram_channels.append(
                TelegramChannelConfig(
                    channel=p["channel"],
                    enabled=True,
                    fetch_limit=int(p.get("fetch_limit", 20)),
                    category=entry.id,
                )
            )
        elif entry.type == "github":
            github_list.append(
                GitHubSourceConfig(
                    type=p.get("type", "repo_releases"),
                    username=p.get("username"),
                    owner=p.get("owner"),
                    repo=p.get("repo"),
                    since=p.get("since"),
                    language=p.get("language"),
                    spoken_language=p.get("spoken_language"),
                    enabled=True,
                    category=entry.id,
                )
            )
        elif entry.type == "reddit":
            if "fetch_comments" in p:
                reddit_comments = int(p["fetch_comments"])
            if p.get("subreddit"):
                reddit_subreddits.append(
                    RedditSubredditConfig(
                        subreddit=p["subreddit"],
                        enabled=True,
                        sort=p.get("sort", "hot"),
                        time_filter=p.get("time_filter", "day"),
                        fetch_limit=int(p.get("fetch_limit", 15)),
                        min_score=int(p.get("min_score", 50)),
                        category=entry.id,
                    )
                )
            elif p.get("username"):
                reddit_users.append(
                    RedditUserConfig(
                        username=p["username"],
                        enabled=True,
                        sort=p.get("sort", "new"),
                        fetch_limit=int(p.get("fetch_limit", 10)),
                        category=entry.id,
                    )
                )
        elif entry.type == "google_news":
            cfg_obj = GoogleNewsConfig(
                enabled=True,
                query=p.get("query", ""),
                language=p.get("language", "en"),
                country=p.get("country", "US"),
                ceid=p.get("ceid"),
                max_results=int(p.get("max_results", 30)),
                category=entry.id,
            )
            if gn_cfg is None:
                gn_cfg = cfg_obj
            else:
                extra_entries.append(entry)
        elif entry.type == "gdelt":
            cfg_obj = GDELTConfig(
                enabled=True,
                query=p.get("query", ""),
                mode=p.get("mode", "ArtList"),
                max_records=int(p.get("max_records", 30)),
                timespan=p.get("timespan"),
                language=p.get("language"),
                country=p.get("country"),
                category=entry.id,
            )
            if gdelt_cfg is None:
                gdelt_cfg = cfg_obj
            else:
                extra_entries.append(entry)
        elif entry.type == "twitter":
            cfg_obj = TwitterConfig(
                enabled=True,
                mode=p.get("mode", "apify"),
                users=list(p.get("users", [])),
                keywords=list(p.get("keywords", [])),
                fetch_limit=int(p.get("fetch_limit", 10)),
                category=entry.id,
                fetch_reply_text=bool(p.get("fetch_reply_text", False)),
                max_replies_per_tweet=int(p.get("max_replies_per_tweet", 3)),
                max_tweets_to_expand=int(p.get("max_tweets_to_expand", 10)),
                reply_min_likes=int(p.get("reply_min_likes", 0)),
                apify_token_env=p.get("apify_token_env", "APIFY_TOKEN"),
                actor_id=p.get("actor_id", "altimis~scweet"),
                cookie_dir=p.get("cookie_dir", "data"),
                cookie_file_pattern=p.get("cookie_file_pattern", "x_cookies_*.json"),
            )
            if twitter_cfg is None:
                twitter_cfg = cfg_obj
            else:
                extra_entries.append(entry)
        elif entry.type == "openbb":
            if p.get("fetch_filings"):
                openbb_fetch_filings = True
            openbb_watchlists.append(
                OpenBBWatchlist(
                    name=entry.name,
                    symbols=list(p.get("symbols", [])),
                    enabled=True,
                    provider=p.get("provider", "yfinance"),
                    fetch_limit=int(p.get("fetch_limit", 20)),
                    category=entry.id,
                )
            )

    sources_cfg = SourcesConfig(
        github=github_list,
        hackernews=hn_cfg,
        rss=rss_list,
        reddit=RedditConfig(
            enabled=bool(reddit_subreddits or reddit_users),
            subreddits=reddit_subreddits,
            users=reddit_users,
            fetch_comments=reddit_comments,
        ),
        telegram=TelegramConfig(
            enabled=bool(telegram_channels),
            channels=telegram_channels,
        ),
        twitter=twitter_cfg,
        openbb=OpenBBConfig(
            enabled=bool(openbb_watchlists),
            watchlists=openbb_watchlists,
            fetch_filings=openbb_fetch_filings,
        )
        if openbb_watchlists
        else None,
        gdelt=gdelt_cfg,
        google_news=gn_cfg,
    )

    # Dummy AI block satisfies Horizon's Config model; horizon-radar NEVER invokes any LLM.
    dummy_ai = AIConfig(provider=AIProvider.OLLAMA, model="unused", api_key_env="")
    horizon_config = Config(
        ai=dummy_ai,
        sources=sources_cfg,
        collection=CollectionConfig(time_window_hours=hours),
    )
    return horizon_config, extra_entries, source_lookup


def _normalize_item(item: Any, source_lookup: dict[str, SourceEntry]) -> NormalizedItem:
    meta = dict(item.metadata or {})
    source_type = item.source_type.value if hasattr(item.source_type, "value") else str(item.source_type)

    # Restore exact source entry via category tag we injected when constructing Horizon Config
    source_id = str(meta.get("category") or "").strip().lower()
    entry = source_lookup.get(source_id)

    if entry is None:
        # Fallback match by feed_name / channel / single-type match
        feed_name = meta.get("feed_name")
        channel = meta.get("channel")
        for candidate in source_lookup.values():
            if candidate.type == source_type:
                if feed_name and candidate.name == feed_name:
                    entry = candidate
                    break
                if channel and candidate.params.get("channel") == channel:
                    entry = candidate
                    break
        if entry is None:
            same_type = [c for c in source_lookup.values() if c.type == source_type]
            if len(same_type) == 1:
                entry = same_type[0]

    if entry is not None:
        resolved_id = entry.id
        resolved_name = entry.name
        resolved_tags = list(entry.tags)
    else:
        resolved_id = source_id or source_type
        resolved_name = str(
            meta.get("feed_name")
            or meta.get("channel")
            or meta.get("source_name")
            or source_type
        )
        resolved_tags = [source_type]

    comments = [
        CommentItem(
            author=c.author,
            text=c.text,
            score=c.score,
            replies=c.replies,
        )
        for c in (item.comments or [])
    ]

    raw_score = meta.get("score")
    score = int(raw_score) if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool) else None

    return NormalizedItem(
        id=item.id,
        source_id=resolved_id,
        source_name=resolved_name,
        source_type=source_type,
        tags=resolved_tags,
        title=item.title,
        url=str(item.url),
        author=item.author,
        published_at=item.published_at,
        fetched_at=item.fetched_at,
        score=score,
        content=item.content,
        comments=comments,
        comment_count=len(comments),
        metadata=meta,
    )


async def _fetch_extra_entry(
    entry: SourceEntry,
    since: datetime,
    client: httpx.AsyncClient,
) -> tuple[SourceOutcomeSummary, list[Any]]:
    from src.models import GDELTConfig, GoogleNewsConfig, HackerNewsConfig, TwitterConfig
    from src.scrapers.gdelt import GDELTScraper
    from src.scrapers.google_news import GoogleNewsScraper
    from src.scrapers.hackernews import HackerNewsScraper
    from src.scrapers.twitter import TwitterScraper
    from src.scrapers.twitter_playwright import TwitterPlaywrightScraper

    p = dict(entry.params)
    try:
        if entry.type == "google_news":
            scraper = GoogleNewsScraper(
                GoogleNewsConfig(
                    enabled=True,
                    query=p.get("query", ""),
                    language=p.get("language", "en"),
                    country=p.get("country", "US"),
                    ceid=p.get("ceid"),
                    max_results=int(p.get("max_results", 30)),
                    category=entry.id,
                ),
                client,
            )
        elif entry.type == "gdelt":
            scraper = GDELTScraper(
                GDELTConfig(
                    enabled=True,
                    query=p.get("query", ""),
                    mode=p.get("mode", "ArtList"),
                    max_records=int(p.get("max_records", 30)),
                    timespan=p.get("timespan"),
                    language=p.get("language"),
                    country=p.get("country"),
                    category=entry.id,
                ),
                client,
            )
        elif entry.type == "hackernews":
            scraper = HackerNewsScraper(
                HackerNewsConfig(
                    enabled=True,
                    fetch_top_stories=int(p.get("fetch_top_stories", 20)),
                    min_score=int(p.get("min_score", 100)),
                    category=entry.id,
                ),
                client,
            )
        elif entry.type == "twitter":
            t_cfg = TwitterConfig(
                enabled=True,
                mode=p.get("mode", "apify"),
                users=list(p.get("users", [])),
                keywords=list(p.get("keywords", [])),
                fetch_limit=int(p.get("fetch_limit", 10)),
                category=entry.id,
            )
            scraper = (
                TwitterPlaywrightScraper(t_cfg)
                if t_cfg.mode == "playwright"
                else TwitterScraper(t_cfg, client)
            )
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

        res = await scraper.fetch(since)
        err = "; ".join(f"{k}: {v}" for k, v in res.failures.items()) or None
        return (
            SourceOutcomeSummary(
                source=entry.name,
                status=res.status,
                item_count=len(res.items),
                error=err,
                failures=dict(res.failures),
            ),
            list(res.items),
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
    """Run Horizon's scrapers concurrently in-memory and return normalized deduplicated items."""
    ensure_horizon_importable(horizon_path)

    from dotenv import load_dotenv
    from rich.console import Console
    from src.cli.icons import get_icons
    from src.processing.deduplication import merge_cross_source_duplicates
    from src.scrapers.collector import SourceCollector

    load_dotenv()

    horizon_config, extra_entries, source_lookup = build_horizon_config(
        sources,
        hours=hours,
        adhoc_rss_urls=adhoc_rss_urls,
        search_query=search_query,
        search_engines=search_engines,
        search_language=search_language,
        search_country=search_country,
        search_max_results=search_max_results,
    )

    now = datetime.now(timezone.utc)
    since = now - timedelta(hours=hours)
    run_id = now.strftime("run_%Y%m%d_%H%M%S_%f")[:24]

    console = Console(stderr=True, quiet=quiet)
    collector = SourceCollector(horizon_config, console, get_icons("emoji"))
    report = await collector.fetch(since)

    outcomes: list[SourceOutcomeSummary] = [
        SourceOutcomeSummary(
            source=o.source_name,
            status=o.status,
            item_count=len(o.items),
            error=o.error,
            failures=dict(o.failures),
        )
        for o in report.outcomes
    ]
    raw_items: list[Any] = list(report.items)

    if extra_entries:
        async with httpx.AsyncClient(timeout=30.0) as client:
            extra_results = await asyncio.gather(
                *(_fetch_extra_entry(entry, since, client) for entry in extra_entries)
            )
        for outcome, items in extra_results:
            outcomes.append(outcome)
            raw_items.extend(items)

    merged = merge_cross_source_duplicates(raw_items)
    normalized = [_normalize_item(item, source_lookup) for item in merged]

    if not outcomes:
        overall_status = "not_attempted"
    elif all(o.status == "failure" for o in outcomes):
        overall_status = "failure"
    elif any(o.status in {"failure", "partial_failure"} for o in outcomes):
        overall_status = "partial_failure"
    else:
        overall_status = "success"

    meta = RunMeta(
        run_id=run_id,
        fetched_at=now,
        since=since,
        window_hours=hours,
        status=overall_status,
        preset=preset,
        selected_sources=list(source_lookup.keys()),
        search_query=search_query,
        raw_before_merge=len(raw_items),
        deduped_count=len(normalized),
        outcomes=outcomes,
    )
    return meta, normalized
