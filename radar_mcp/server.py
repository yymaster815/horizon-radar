#!/usr/bin/env python3
"""Thin MCP server over `RadarService` (zero LLM calls inside).

Allows any MCP-compatible AI personal assistant to inspect/manage sources, run dynamic
multi-source fetches, apply deterministic code-level filters, pull fulltext on demand,
and export/archive raw feeds while keeping context token usage minimal.
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from time import perf_counter
from typing import Any, Awaitable, Callable, Literal

from mcp.server.fastmcp import FastMCP

from radar_core.models import (
    FetchRequest,
    FilterSpec,
    PresetSpec,
    SearchEngineKind,
    SourceEntry,
    SourceKind,
)
from radar_core.service import RadarService

mcp = FastMCP(name="horizon-radar")

_SERVICE: RadarService | None = None


def _get_service() -> RadarService:
    global _SERVICE
    if _SERVICE is None:
        _SERVICE = RadarService(
            workspace_dir=os.environ.get("RADAR_WORKSPACE", "."),
            config_dir=os.environ.get("RADAR_CONFIG_DIR"),
            data_dir=os.environ.get("RADAR_DATA_DIR"),
            horizon_path=os.environ.get("HORIZON_PATH"),
        )
    return _SERVICE


def configure_service(
    *,
    workspace_dir: str = ".",
    config_dir: str | None = None,
    data_dir: str | None = None,
    horizon_path: str | None = None,
) -> RadarService:
    global _SERVICE
    _SERVICE = RadarService(
        workspace_dir=workspace_dir,
        config_dir=config_dir,
        data_dir=data_dir,
        horizon_path=horizon_path,
    )
    return _SERVICE


def _ok(tool: str, data: dict[str, Any], duration_ms: float) -> dict[str, Any]:
    return {
        "ok": True,
        "tool": tool,
        "data": data,
        "meta": {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "duration_ms": round(duration_ms, 2),
        },
    }


def _err(tool: str, exc: Exception, duration_ms: float) -> dict[str, Any]:
    return {
        "ok": False,
        "tool": tool,
        "error": {
            "type": type(exc).__name__,
            "message": str(exc),
        },
        "meta": {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "duration_ms": round(duration_ms, 2),
        },
    }


def _run_sync(tool: str, fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    t0 = perf_counter()
    try:
        return _ok(tool, fn(), (perf_counter() - t0) * 1000)
    except Exception as exc:
        return _err(tool, exc, (perf_counter() - t0) * 1000)


async def _run_async(tool: str, fn: Callable[[], Awaitable[dict[str, Any]]]) -> dict[str, Any]:
    t0 = perf_counter()
    try:
        return _ok(tool, await fn(), (perf_counter() - t0) * 1000)
    except Exception as exc:
        return _err(tool, exc, (perf_counter() - t0) * 1000)


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    return datetime.fromisoformat(text)


# ----------------------------------------------------------------------
# Read-only MCP Resources
# ----------------------------------------------------------------------


@mcp.resource("radar://catalog")
def resource_catalog() -> str:
    """Registered sources and direction presets."""
    return json.dumps(_get_service().list_catalog(), ensure_ascii=False, indent=2)


@mcp.resource("radar://runs")
def resource_runs() -> str:
    """Recent cached fetch run snapshots."""
    return json.dumps(_get_service().list_runs(limit=20), ensure_ascii=False, indent=2)


# ----------------------------------------------------------------------
# Persistent Catalog Tools (mutate config/sources.json & config/presets.json)
# ----------------------------------------------------------------------


@mcp.tool()
def radar_list_sources(
    enabled_only: bool = False,
    tag: str | None = None,
    source_type: str | None = None,
) -> dict[str, Any]:
    """List registered sources and reusable direction presets."""
    return _run_sync(
        "radar_list_sources",
        lambda: _get_service().list_catalog(
            enabled_only=enabled_only,
            tag=tag,
            source_type=source_type,
        ),
    )


@mcp.tool()
def radar_manage_source(
    action: Literal["add", "update", "enable", "disable", "remove"],
    source_id: str,
    name: str | None = None,
    source_type: SourceKind | None = None,
    enabled: bool | None = None,
    tags: list[str] | None = None,
    add_tags: list[str] | None = None,
    remove_tags: list[str] | None = None,
    params: dict[str, Any] | None = None,
    merge_params: bool = True,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Persistently add, update, enable, disable, or remove a source in config/sources.json."""
    def _exec() -> dict[str, Any]:
        svc = _get_service()
        if action == "add":
            if not name or not source_type:
                raise ValueError("`name` and `source_type` are required when action='add'.")
            entry = SourceEntry(
                id=source_id,
                name=name,
                type=source_type,
                enabled=True if enabled is None else enabled,
                tags=tags or [],
                params=params or {},
            )
            return svc.add_source(entry, overwrite=overwrite)
        if action == "update":
            return svc.update_source(
                source_id,
                name=name,
                enabled=enabled,
                tags=tags,
                add_tags=add_tags,
                remove_tags=remove_tags,
                params=params,
                merge_params=merge_params,
            )
        if action == "enable":
            return svc.update_source(source_id, enabled=True)
        if action == "disable":
            return svc.update_source(source_id, enabled=False)
        if action == "remove":
            return svc.remove_source(source_id)
        raise ValueError(f"Unsupported action: {action!r}")

    return _run_sync("radar_manage_source", _exec)


@mcp.tool()
def radar_manage_preset(
    action: Literal["save", "remove"],
    name: str,
    description: str = "",
    hours: int | None = None,
    sources: list[str] | None = None,
    tags: list[str] | None = None,
    exclude_sources: list[str] | None = None,
    search_query: str | None = None,
    search_engines: list[SearchEngineKind] | None = None,
    default_filter: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Persistently save or remove a direction preset in config/presets.json.

    Omit `hours` (or pass null) to inherit the global `default_hours` from config/sources.json.
    """
    def _exec() -> dict[str, Any]:
        svc = _get_service()
        if action == "remove":
            return svc.remove_preset(name)
        preset = PresetSpec(
            description=description,
            hours=hours,
            sources=sources or [],
            tags=tags or [],
            exclude_sources=exclude_sources or [],
            search_query=search_query,
            search_engines=search_engines or [],
            default_filter=FilterSpec.model_validate(default_filter or {}),
        )
        return svc.save_preset(name, preset)

    return _run_sync("radar_manage_preset", _exec)


@mcp.tool()
def radar_set_default_hours(hours: int) -> dict[str, Any]:
    """Persistently set the global default fetch time window (`default_hours`) in config/sources.json."""
    return _run_sync(
        "radar_set_default_hours",
        lambda: _get_service().set_default_hours(hours),
    )


# ----------------------------------------------------------------------
# One-off Runtime Fetch, Filter, On-Demand Extraction & Export Tools
# ----------------------------------------------------------------------


@mcp.tool()
async def radar_fetch(
    preset: str | None = None,
    sources: list[str] | None = None,
    tags: list[str] | None = None,
    exclude_sources: list[str] | None = None,
    adhoc_rss_urls: list[str] | None = None,
    search_query: str | None = None,
    search_engines: list[SearchEngineKind] | None = None,
    search_language: str = "en",
    search_country: str = "US",
    search_max_results: int = 30,
    hours: int | None = None,
    include_keywords: list[str] | None = None,
    keyword_match: Literal["any", "all"] = "any",
    exclude_keywords: list[str] | None = None,
    regex: str | None = None,
    min_score: int | None = None,
    has_comments: bool | None = None,
    only_unseen: bool = False,
    sort_by: Literal["published_at", "score", "comments", "source"] = "published_at",
    sort_desc: bool = True,
    limit: int | None = 30,
    snippet_chars: int = 200,
    compact: bool = True,
    mark_seen: bool = False,
) -> dict[str, Any]:
    """One-off dynamic multi-source fetch + deterministic filter.

    Never modifies config files. Caches the full run snapshot locally under `run_id` and returns
    a compact manifest by default so AI can triage items cheaply before pulling fulltext.
    """
    filter_kwargs: dict[str, Any] = {
        "sort_by": sort_by,
        "sort_desc": sort_desc,
    }
    if include_keywords:
        filter_kwargs["include_keywords"] = include_keywords
        filter_kwargs["keyword_match"] = keyword_match
    if exclude_keywords:
        filter_kwargs["exclude_keywords"] = exclude_keywords
    if regex:
        filter_kwargs["regex"] = regex
    if min_score is not None:
        filter_kwargs["min_score"] = min_score
    if has_comments is not None:
        filter_kwargs["has_comments"] = has_comments
    if only_unseen:
        filter_kwargs["only_unseen"] = True
    if limit is not None:
        filter_kwargs["limit"] = limit

    req = FetchRequest(
        preset=preset,
        sources=sources or [],
        tags=tags or [],
        exclude_sources=exclude_sources or [],
        adhoc_rss_urls=adhoc_rss_urls or [],
        search_query=search_query,
        search_engines=search_engines or ["google_news"],
        search_language=search_language,
        search_country=search_country,
        search_max_results=search_max_results,
        hours=hours,
        filter=FilterSpec(**filter_kwargs),
        snippet_chars=snippet_chars,
        mark_seen=mark_seen,
    )
    return await _run_async(
        "radar_fetch",
        lambda: _get_service().fetch(req, quiet=True, compact=compact),
    )


@mcp.tool()
def radar_filter_run(
    run_id: str = "latest",
    sources: list[str] | None = None,
    exclude_sources: list[str] | None = None,
    source_types: list[str] | None = None,
    tags: list[str] | None = None,
    tags_match: Literal["any", "all"] = "any",
    include_keywords: list[str] | None = None,
    keyword_match: Literal["any", "all"] = "any",
    exclude_keywords: list[str] | None = None,
    regex: str | None = None,
    search_in_comments: bool = False,
    min_score: int | None = None,
    has_comments: bool | None = None,
    published_after: str | None = None,
    published_before: str | None = None,
    only_unseen: bool = False,
    sort_by: Literal["published_at", "score", "comments", "source"] = "published_at",
    sort_desc: bool = True,
    offset: int = 0,
    limit: int | None = 30,
    snippet_chars: int = 200,
    compact: bool = True,
) -> dict[str, Any]:
    """Re-filter a cached run snapshot with new deterministic criteria without re-fetching."""
    spec = FilterSpec(
        sources=sources or [],
        exclude_sources=exclude_sources or [],
        source_types=source_types or [],
        tags=tags or [],
        tags_match=tags_match,
        include_keywords=include_keywords or [],
        keyword_match=keyword_match,
        exclude_keywords=exclude_keywords or [],
        regex=regex,
        search_in_comments=search_in_comments,
        min_score=min_score,
        has_comments=has_comments,
        published_after=_parse_dt(published_after),
        published_before=_parse_dt(published_before),
        only_unseen=only_unseen,
        sort_by=sort_by,
        sort_desc=sort_desc,
        offset=offset,
        limit=limit,
    )
    return _run_sync(
        "radar_filter_run",
        lambda: _get_service().filter_run(
            run_id,
            spec,
            compact=compact,
            snippet_chars=snippet_chars,
        ),
    )


@mcp.tool()
async def radar_get_items(
    item_ids: list[str],
    run_id: str = "latest",
    extract_fulltext: bool = False,
    force_extract: bool = False,
    include_comments: bool = True,
    max_content_chars: int | None = None,
) -> dict[str, Any]:
    """Fetch full content and comments ONLY for selected item IDs from a cached run."""
    return await _run_async(
        "radar_get_items",
        lambda: _get_service().get_items(
            run_id,
            item_ids,
            extract_fulltext=extract_fulltext,
            force_extract=force_extract,
            include_comments=include_comments,
            max_content_chars=max_content_chars,
        ),
    )


@mcp.tool()
async def radar_extract_url(
    urls: list[str],
    max_chars: int | None = None,
) -> dict[str, Any]:
    """Extract clean article fulltext from arbitrary URL(s) on demand via trafilatura."""
    return await _run_async(
        "radar_extract_url",
        lambda: _get_service().extract_urls(urls, max_chars=max_chars),
    )


@mcp.tool()
def radar_mark_seen(
    run_id: str = "latest",
    item_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Mark all or selected items in a run as seen for incremental deduplication."""
    return _run_sync(
        "radar_mark_seen",
        lambda: _get_service().mark_seen(run_id, item_ids),
    )


@mcp.tool()
def radar_export(
    run_id: str = "latest",
    item_ids: list[str] | None = None,
    fmt: Literal["md", "json", "compact-json"] = "md",
    output_path: str | None = None,
    include_comments: bool = True,
    mark_seen: bool = False,
) -> dict[str, Any]:
    """Export raw items from a cached run to a local Markdown or JSON file."""
    return _run_sync(
        "radar_export",
        lambda: _get_service().export_run(
            run_id,
            item_ids=item_ids,
            fmt=fmt,
            output_path=output_path,
            include_comments=include_comments,
            mark_seen=mark_seen,
        ),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Horizon Radar MCP Server (stdio)")
    parser.add_argument("--workspace", default=os.environ.get("RADAR_WORKSPACE", "."))
    parser.add_argument("--config-dir", default=os.environ.get("RADAR_CONFIG_DIR"))
    parser.add_argument("--data-dir", default=os.environ.get("RADAR_DATA_DIR"))
    parser.add_argument("--horizon-path", default=os.environ.get("HORIZON_PATH"))
    args = parser.parse_args()

    configure_service(
        workspace_dir=args.workspace,
        config_dir=args.config_dir,
        data_dir=args.data_dir,
        horizon_path=args.horizon_path,
    )
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
