"""Tests for deterministic code-level filters, sorting, and pagination."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from radar_core.filters import apply_filter
from radar_core.models import CommentItem, FilterSpec, NormalizedItem


def _sample_items() -> list[NormalizedItem]:
    now = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)
    return [
        NormalizedItem(
            id="hn:1",
            source_id="hn-top",
            source_name="Hacker News",
            source_type="hackernews",
            tags=["ai", "community", "en"],
            title="MCP Server Architecture for Local AI Agents",
            url="https://example.com/mcp-agents",
            published_at=now - timedelta(hours=2),
            score=420,
            content="Building deterministic tool servers for personal assistants.",
            comments=[CommentItem(author="alice", text="Great breakdown of token savings.")],
            comment_count=1,
        ),
        NormalizedItem(
            id="rss:2",
            source_id="rss-openai",
            source_name="OpenAI News",
            source_type="rss",
            tags=["ai", "ai-labs", "en"],
            title="New Inference Benchmark Release",
            url="https://example.com/inference-bench",
            published_at=now - timedelta(hours=1),
            score=None,
            content="<p>Faster <a href='https://x.test'>decoding</a> with lower latency.</p>",
            comments=[],
            comment_count=0,
        ),
        NormalizedItem(
            id="tg:3",
            source_id="tg-zaihuapd",
            source_name="Telegram @zaihuapd",
            source_type="telegram",
            tags=["ai", "cn"],
            title="某 AI 初创公司宣布完成 A轮 融资",
            url="https://example.com/funding",
            published_at=now - timedelta(hours=5),
            score=None,
            content="该公司主打 AI Agent 赛道。",
            comments=[],
            comment_count=0,
        ),
    ]


def test_keyword_include_exclude_and_html_stripping():
    items = _sample_items()

    # HTML attribute "href" must NOT match after HTML stripping
    matched, _ = apply_filter(items, FilterSpec(include_keywords=["href"]))
    assert matched == []

    # Include "agent", exclude "融资"
    matched, stats = apply_filter(
        items,
        FilterSpec(include_keywords=["agent"], exclude_keywords=["融资"]),
    )
    assert [it.id for it in matched] == ["hn:1"]
    assert stats["dropped_by_exclude"] == 1


def test_tags_score_comments_and_seen_filters():
    items = _sample_items()

    matched, _ = apply_filter(items, FilterSpec(tags=["ai", "ai-labs"], tags_match="all"))
    assert [it.id for it in matched] == ["rss:2"]

    matched, _ = apply_filter(items, FilterSpec(min_score=200, has_comments=True))
    assert [it.id for it in matched] == ["hn:1"]

    matched, stats = apply_filter(
        items,
        FilterSpec(only_unseen=True),
        seen_ids={"hn:1"},
        seen_urls={"https://example.com/funding"},
    )
    assert [it.id for it in matched] == ["rss:2"]
    assert stats["dropped_by_seen"] == 2


def test_regex_comment_search_sort_and_pagination():
    items = _sample_items()

    # Keyword only in comment should require search_in_comments=True
    matched_no, _ = apply_filter(items, FilterSpec(include_keywords=["token savings"]))
    assert matched_no == []
    matched_yes, _ = apply_filter(
        items,
        FilterSpec(include_keywords=["token savings"], search_in_comments=True),
    )
    assert [it.id for it in matched_yes] == ["hn:1"]

    # Sort by published_at desc with offset & limit
    matched_page, stats = apply_filter(
        items,
        FilterSpec(sort_by="published_at", sort_desc=True, offset=1, limit=1),
    )
    assert [it.id for it in matched_page] == ["hn:1"]
    assert stats["after_filter"] == 3
    assert stats["returned"] == 1
