"""Tests for dynamic in-memory Horizon Config assembly."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from radar_core.fetcher import (
    build_horizon_config,
    convert_html_preserving_links,
    extract_http_links,
    filter_x_links,
    normalize_horizon_item,
)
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


def test_convert_html_preserving_links_keeps_anchors_and_skips_image_wrappers():
    sample_html = (
        '<p><strong>Anthropic</strong> shared an update '
        '(<a href="https://x.com/AnthropicAI/status/123456">Anthropic</a>, '
        '<a href="https://x.com/METR_Evals/status/654321">METR [evals]</a>).</p>'
        '<p><a href="https://cdn.example.com/banner.png"><img src="banner.png"/></a></p>'
        '<p><a href="mailto:test@example.com">Email</a> and <a href="#top">Top</a></p>'
    )
    rendered = convert_html_preserving_links(sample_html, "text/html")

    assert "[Anthropic](https://x.com/AnthropicAI/status/123456)" in rendered
    assert "[METR (evals)](https://x.com/METR_Evals/status/654321)" in rendered
    assert "cdn.example.com/banner.png" not in rendered
    assert "Email" in rendered
    assert "mailto:" not in rendered


def test_normalize_horizon_item_extracts_links_and_keeps_compact_snippet_clean():
    now = datetime(2026, 12, 28, 0, 0, tzinfo=timezone.utc)
    source_entry = SourceEntry(
        id="rss-latent-space",
        name="Latent Space & AINews",
        type="rss",
        tags=["ai", "ai-research"],
        params={"url": "https://www.latent.space/feed"},
    )
    raw_item = SimpleNamespace(
        id="rss:ainews:1",
        source_type="rss",
        title="[AINews] Daily Twitter Recap",
        url="https://latent.space/p/ainews-daily/",
        author="AINews",
        published_at=now,
        fetched_at=now,
        content=(
            "Big release from [Anthropic](https://x.com/AnthropicAI/status/111111) "
            "and [OpenAI](https://x.com/OpenAI/status/222222). "
            "Bare homepage https://x.com/ should be ignored."
        ),
        comments=[],
        metadata={"category": "rss-latent-space"},
    )

    normalized = normalize_horizon_item(raw_item, {"rss-latent-space": source_entry})
    assert normalized.metadata["x_links"] == [
        "https://x.com/AnthropicAI/status/111111",
        "https://x.com/OpenAI/status/222222",
    ]
    assert "https://latent.space/p/ainews-daily/" in normalized.metadata["links"]

    # 紧凑摘要应剥离长 URL 以节省 Token，同时保留 x_link_count 提示
    compact = normalized.to_compact(snippet_chars=200)
    assert compact.x_link_count == 2
    assert "https://x.com/AnthropicAI/status/111111" not in compact.snippet
    assert "Big release from Anthropic and OpenAI." in compact.snippet


def test_extract_http_links_and_filter_x_links_strips_trailing_punctuation():
    urls = extract_http_links(
        "See (https://x.com/karpathy/status/999999), https://twitter.com/simonw/status/888888. "
        "Also https://x.com/ and https://example.com/post)."
    )
    assert urls == [
        "https://x.com/karpathy/status/999999",
        "https://twitter.com/simonw/status/888888",
        "https://x.com/",
        "https://example.com/post",
    ]
    assert filter_x_links(urls) == [
        "https://x.com/karpathy/status/999999",
        "https://twitter.com/simonw/status/888888",
    ]
