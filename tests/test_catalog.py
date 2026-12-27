"""Tests for SourceCatalog persistent mutations and non-mutating runtime plan resolution."""

from __future__ import annotations

import pytest

from radar_core.catalog import SourceCatalog
from radar_core.models import FetchRequest, FilterSpec, PresetSpec, SourceEntry


def _make_catalog(tmp_path) -> SourceCatalog:
    cat = SourceCatalog(tmp_path / "config")
    cat.add_source(
        SourceEntry(
            id="hn-top",
            name="Hacker News",
            type="hackernews",
            enabled=True,
            tags=["ai", "community"],
            params={"fetch_top_stories": 15, "min_score": 100},
        )
    )
    cat.add_source(
        SourceEntry(
            id="rss-openai",
            name="OpenAI News",
            type="rss",
            enabled=True,
            tags=["ai", "ai-labs"],
            params={"url": "https://openai.com/news/rss.xml"},
        )
    )
    cat.add_source(
        SourceEntry(
            id="x-watch",
            name="X Watch",
            type="twitter",
            enabled=False,
            tags=["ai", "x"],
            params={"mode": "apify", "users": ["karpathy"], "keywords": []},
        )
    )
    cat.save_preset(
        "ai-labs",
        PresetSpec(
            description="Official labs only",
            hours=72,
            tags=["ai-labs"],
            default_filter=FilterSpec(sort_by="score", limit=10),
        ),
    )
    return cat


def test_persistent_source_crud(tmp_path):
    cat = _make_catalog(tmp_path)

    assert len(cat.list_sources()) == 3
    assert len(cat.list_sources(enabled_only=True)) == 2
    assert [s.id for s in cat.list_sources(tag="ai-labs")] == ["rss-openai"]

    # Reject duplicate without overwrite
    with pytest.raises(ValueError):
        cat.add_source(
            SourceEntry(id="hn-top", name="Dup", type="hackernews", params={})
        )

    # Update tags and merge params
    updated = cat.update_source(
        "hn-top",
        add_tags=["Frontpage"],
        remove_tags=["community"],
        params={"min_score": 200},
        merge_params=True,
    )
    assert updated.tags == ["ai", "frontpage"]
    assert updated.params == {"fetch_top_stories": 15, "min_score": 200}

    # Disable & remove
    cat.set_source_enabled("rss-openai", False)
    assert cat.get_source("rss-openai").enabled is False

    removed = cat.remove_source("x-watch")
    assert removed.id == "x-watch"
    assert cat.get_source("x-watch") is None


def test_resolve_fetch_plan_preset_and_oneoff_overrides(tmp_path):
    cat = _make_catalog(tmp_path)
    before_sources = cat.sources_path.read_text(encoding="utf-8")
    before_presets = cat.presets_path.read_text(encoding="utf-8")

    # Preset selection + filter merge
    sources, hours, eff_filter, sq, engines = cat.resolve_fetch_plan(
        FetchRequest(preset="ai-labs", filter=FilterSpec(include_keywords=["GPT"]))
    )
    assert [s.id for s in sources] == ["rss-openai"]
    assert hours == 72
    assert eff_filter.sort_by == "score"
    assert eff_filter.limit == 10
    assert eff_filter.include_keywords == ["GPT"]
    assert sq is None

    # Pure ad-hoc search does not pull all enabled sources unless requested
    sources, hours, _, sq, engines = cat.resolve_fetch_plan(
        FetchRequest(search_query="MCP protocol", search_engines=["google_news", "gdelt"], hours=12)
    )
    assert sources == []
    assert hours == 12
    assert sq == "MCP protocol"
    assert engines == ["google_news", "gdelt"]

    # Explicit source ID can run even a disabled source for one-off use
    sources, _, _, _, _ = cat.resolve_fetch_plan(FetchRequest(sources=["x-watch"]))
    assert [s.id for s in sources] == ["x-watch"]

    # Config files on disk must remain untouched by one-off FetchRequest
    assert cat.sources_path.read_text(encoding="utf-8") == before_sources
    assert cat.presets_path.read_text(encoding="utf-8") == before_presets


def test_default_hours_precedence(tmp_path):
    cat = _make_catalog(tmp_path)
    assert cat.get_default_hours() == 24

    # Persistently change global default_hours to 12
    assert cat.set_default_hours(12) == 12
    assert cat.get_default_hours() == 12

    # 1. No preset, no request.hours -> uses global default_hours (12)
    _, hours, _, _, _ = cat.resolve_fetch_plan(FetchRequest())
    assert hours == 12

    # 2. Preset without explicit hours -> inherits global default_hours (12)
    cat.save_preset("inherit-hours", PresetSpec(description="Inherits global", tags=["ai"]))
    _, hours, _, _, _ = cat.resolve_fetch_plan(FetchRequest(preset="inherit-hours"))
    assert hours == 12

    # 3. Preset with explicit hours (72) -> overrides global default_hours
    _, hours, _, _, _ = cat.resolve_fetch_plan(FetchRequest(preset="ai-labs"))
    assert hours == 72

    # 4. One-off request.hours (6) -> overrides both preset and global
    _, hours, _, _, _ = cat.resolve_fetch_plan(FetchRequest(preset="ai-labs", hours=6))
    assert hours == 6

    with pytest.raises(ValueError):
        cat.set_default_hours(0)

