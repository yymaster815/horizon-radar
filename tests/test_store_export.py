"""Tests for RunStore, SeenStore, and raw Markdown/JSON export."""

from __future__ import annotations

from datetime import datetime, timezone

from radar_core.exporter import export_items
from radar_core.models import CommentItem, NormalizedItem, RunMeta, SourceOutcomeSummary
from radar_core.store import RunStore, SeenStore


def _make_run() -> tuple[RunMeta, list[NormalizedItem]]:
    now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
    meta = RunMeta(
        run_id="run_20261227_120000_0001",
        fetched_at=now,
        since=now,
        window_hours=24,
        status="success",
        preset="ai-core",
        selected_sources=["hn-top"],
        raw_before_merge=2,
        deduped_count=1,
        outcomes=[SourceOutcomeSummary(source="Hacker News", status="success", item_count=1)],
    )
    items = [
        NormalizedItem(
            id="hn:99",
            source_id="hn-top",
            source_name="Hacker News",
            source_type="hackernews",
            tags=["ai", "community"],
            title="Zero-AI Reader Engine",
            url="https://example.com/reader",
            published_at=now,
            score=300,
            content="Clean raw body text.",
            comments=[CommentItem(author="bob", text="Nice architecture.")],
            comment_count=1,
        )
    ]
    return meta, items


def test_run_store_and_seen_store_roundtrip(tmp_path):
    run_store = RunStore(tmp_path / "data")
    seen_store = SeenStore(tmp_path / "data")

    meta, items = _make_run()
    run_store.save_run(meta, items)

    loaded_meta, loaded_items = run_store.load_run("latest")
    assert loaded_meta.run_id == meta.run_id
    assert [it.id for it in loaded_items] == ["hn:99"]

    assert seen_store.mark_seen(loaded_items) == 1
    assert seen_store.mark_seen(loaded_items) == 0  # idempotent
    ids, urls = seen_store.get_seen_keys()
    assert "hn:99" in ids
    assert "https://example.com/reader" in urls

    assert seen_store.clear() == 1
    assert seen_store.stats()["seen_count"] == 0


def test_export_raw_markdown_and_compact_json(tmp_path):
    meta, items = _make_run()
    res_md = export_items(meta, items, data_dir=tmp_path / "data", fmt="md")
    md_text = (tmp_path / "data" / "exports" / f"horizon-raw-2026-12-27-000001.md")
    content = open(res_md["output_path"], encoding="utf-8").read()
    assert "# Horizon Radar Raw Feed · 2026-12-27" in content
    assert "Zero-AI Reader Engine" in content
    assert "Nice architecture." in content
    assert res_md["item_count"] == 1

    res_json = export_items(meta, items, data_dir=tmp_path / "data", fmt="compact-json")
    assert res_json["format"] == "compact-json"
    assert res_json["bytes"] > 0
