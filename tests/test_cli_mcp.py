"""End-to-end tests for CLI `--json` commands and MCP server tool calls."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

from radar_cli.main import main as cli_main
from radar_core.models import NormalizedItem, RunMeta, SourceEntry
from radar_core.store import RunStore
from radar_mcp import server as mcp_server


def _seed_workspace(tmp_path):
    svc = mcp_server.configure_service(workspace_dir=str(tmp_path))
    svc.catalog.add_source(
        SourceEntry(
            id="rss-demo",
            name="Demo Blog",
            type="rss",
            enabled=True,
            tags=["ai", "demo"],
            params={"url": "https://example.com/feed.xml"},
        )
    )
    now = datetime(2026, 12, 27, 8, 0, tzinfo=timezone.utc)
    meta = RunMeta(
        run_id="run_test_001",
        fetched_at=now,
        since=now,
        window_hours=24,
        status="success",
        selected_sources=["rss-demo"],
        raw_before_merge=2,
        deduped_count=2,
    )
    items = [
        NormalizedItem(
            id="rss:a",
            source_id="rss-demo",
            source_name="Demo Blog",
            source_type="rss",
            tags=["ai", "demo"],
            title="Agentic Reader Architecture",
            url="https://example.com/a",
            published_at=now,
            content="Detailed text about agentic reader tools.",
        ),
        NormalizedItem(
            id="rss:b",
            source_id="rss-demo",
            source_name="Demo Blog",
            source_type="rss",
            tags=["ai", "demo"],
            title="Unrelated Sports Update",
            url="https://example.com/b",
            published_at=now,
            content="Match score 2-1.",
        ),
    ]
    RunStore(tmp_path / "data").save_run(meta, items)
    return svc


def test_cli_json_persistent_and_oneoff_workflow(tmp_path, capsys):
    _seed_workspace(tmp_path)

    # Persistent add via CLI
    cli_main(
        [
            "--workspace",
            str(tmp_path),
            "sources",
            "add",
            "--id",
            "rss-new",
            "--name",
            "New Feed",
            "--type",
            "rss",
            "--url",
            "https://example.com/new.xml",
            "--tags",
            "ai,news",
            "--json",
        ]
    )
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["data"]["source"]["id"] == "rss-new"

    # Re-filter cached snapshot via CLI (returns compact manifest by default)
    cli_main(
        [
            "--workspace",
            str(tmp_path),
            "filter",
            "latest",
            "--include",
            "agentic",
            "--json",
        ]
    )
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["data"]["mode"] == "compact"
    assert [it["id"] for it in out["data"]["items"]] == ["rss:a"]

    # Inspect selected item full detail via CLI
    cli_main(
        [
            "--workspace",
            str(tmp_path),
            "items",
            "latest",
            "--ids",
            "rss:a",
            "--json",
        ]
    )
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["data"]["found"] == 1
    assert out["data"]["items"][0]["content"] == "Detailed text about agentic reader tools."

    # Persistently update global default_hours via CLI
    cli_main(["--workspace", str(tmp_path), "config", "set-hours", "18", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["data"]["default_hours"] == 18

    cli_main(["--workspace", str(tmp_path), "config", "show", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["data"]["default_hours"] == 18


def test_mcp_tools_end_to_end(tmp_path):
    _seed_workspace(tmp_path)

    # List catalog
    res = mcp_server.radar_list_sources()
    assert res["ok"] is True
    assert res["data"]["source_count"] == 1
    assert res["data"]["default_hours"] == 24

    # Persistently change global default_hours via MCP
    res_hrs = mcp_server.radar_set_default_hours(12)
    assert res_hrs["ok"] is True
    assert res_hrs["data"]["default_hours"] == 12
    assert mcp_server.radar_list_sources()["data"]["default_hours"] == 12

    # Persistent source mutation + preset save
    res_add = mcp_server.radar_manage_source(
        action="add",
        source_id="tg-demo",
        name="TG Demo",
        source_type="telegram",
        tags=["cn"],
        params={"channel": "demo"},
    )
    assert res_add["ok"] is True

    res_preset = mcp_server.radar_manage_preset(
        action="save",
        name="demo-dir",
        description="Demo direction",
        tags=["ai"],
        hours=12,
    )
    assert res_preset["ok"] is True

    # Filter cached run
    res_filter = mcp_server.radar_filter_run(
        run_id="latest",
        include_keywords=["agentic"],
    )
    assert res_filter["ok"] is True
    assert [it["id"] for it in res_filter["data"]["items"]] == ["rss:a"]

    # Fetch selected item detail
    res_items = asyncio.run(mcp_server.radar_get_items(item_ids=["rss:a"], run_id="latest"))
    assert res_items["ok"] is True
    assert res_items["data"]["items"][0]["title"] == "Agentic Reader Architecture"

    # Mark seen & verify only_unseen drops it
    res_seen = mcp_server.radar_mark_seen(run_id="latest", item_ids=["rss:a"])
    assert res_seen["ok"] is True
    assert res_seen["data"]["newly_added"] == 1

    res_unseen = mcp_server.radar_filter_run(run_id="latest", only_unseen=True)
    assert [it["id"] for it in res_unseen["data"]["items"]] == ["rss:b"]

    # Export selected item to local Markdown
    res_exp = mcp_server.radar_export(run_id="latest", item_ids=["rss:a"], fmt="md")
    assert res_exp["ok"] is True
    assert res_exp["data"]["item_count"] == 1
