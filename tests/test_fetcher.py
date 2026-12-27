"""Tests for dynamic in-memory Horizon Config assembly."""

from __future__ import annotations

from radar_core.fetcher import build_horizon_config
from radar_core.models import SourceEntry


def test_build_horizon_config_selected_sources_and_dynamic_search():
    entries = [
        SourceEntry(
            id="hn-top",
            name="HN",
            type="hackernews",
            tags=["community"],
            params={"fetch_top_stories": 15, "min_score": 120},
        ),
        SourceEntry(
            id="rss-simon",
            name="Simon Willison",
            type="rss",
            tags=["ai"],
            params={"url": "https://simonwillison.net/atom/everything/"},
        ),
        SourceEntry(
            id="tg-zaihuapd",
            name="Telegram @zaihuapd",
            type="telegram",
            tags=["cn"],
            params={"channel": "zaihuapd", "fetch_limit": 10},
        ),
    ]

    cfg, extra, lookup = build_horizon_config(
        entries,
        hours=48,
        adhoc_rss_urls=["https://openai.com/news/rss.xml"],
        search_query="AI agent OR MCP",
        search_engines=["google_news", "gdelt"],
        search_language="en",
        search_country="US",
        search_max_results=20,
    )

    assert extra == []
    assert cfg.collection.time_window_hours == 48
    assert cfg.sources.hackernews.enabled is True
    assert cfg.sources.hackernews.min_score == 120
    assert cfg.sources.hackernews.category == "hn-top"
    assert len(cfg.sources.rss) == 2
    assert cfg.sources.rss[0].category == "rss-simon"
    assert cfg.sources.telegram.enabled is True
    assert cfg.sources.telegram.channels[0].category == "tg-zaihuapd"
    assert cfg.sources.google_news is not None
    assert cfg.sources.google_news.enabled is True
    assert cfg.sources.google_news.query == "AI agent OR MCP"
    assert cfg.sources.gdelt is not None
    assert cfg.sources.gdelt.enabled is True
    assert cfg.sources.gdelt.query == "AI agent OR MCP"
    assert cfg.sources.reddit.enabled is False
    assert "adhoc-google-news" in lookup
    assert "adhoc-gdelt" in lookup


def test_build_horizon_config_multiple_google_news_spills_to_extra():
    entries = [
        SourceEntry(
            id="gn-ai",
            name="GN AI",
            type="google_news",
            params={"query": "LLM"},
        ),
        SourceEntry(
            id="gn-sec",
            name="GN Security",
            type="google_news",
            params={"query": "CVE"},
        ),
    ]
    cfg, extra, _ = build_horizon_config(entries, hours=24)
    assert cfg.sources.google_news is not None
    assert cfg.sources.google_news.query == "LLM"
    assert [e.id for e in extra] == ["gn-sec"]
