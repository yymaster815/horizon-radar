#!/usr/bin/env python3
"""Horizon Radar 的轻量 MCP Server（基于 FastMCP / stdio，与 CLI 共用 RadarService 内核）。

向 AI 个人助理暴露 10 个核心工具与 2 个只读资源，全程不调用任何外部大模型，
并通过「先返回紧凑目录，再按 ID 拉取全文」控制上下文 Token 消耗。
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

# 进程级单例服务对象，由 CLI 参数或环境变量初始化
_RADAR_SERVICE: RadarService | None = None


def get_radar_service() -> RadarService:
    """懒加载并返回当前 MCP 进程复用的 RadarService 实例。"""
    global _RADAR_SERVICE
    if _RADAR_SERVICE is None:
        _RADAR_SERVICE = RadarService(
            workspace_dir=os.environ.get("RADAR_WORKSPACE", "."),
            config_dir=os.environ.get("RADAR_CONFIG_DIR"),
            data_dir=os.environ.get("RADAR_DATA_DIR"),
            horizon_path=os.environ.get("HORIZON_PATH"),
        )
    return _RADAR_SERVICE


def configure_service(
    *,
    workspace_dir: str = ".",
    config_dir: str | None = None,
    data_dir: str | None = None,
    horizon_path: str | None = None,
) -> RadarService:
    """显式重置并配置 RadarService（供启动参数注入及自动化测试使用）。"""
    global _RADAR_SERVICE
    _RADAR_SERVICE = RadarService(
        workspace_dir=workspace_dir,
        config_dir=config_dir,
        data_dir=data_dir,
        horizon_path=horizon_path,
    )
    return _RADAR_SERVICE


def build_success_response(
    tool_name: str,
    data: dict[str, Any],
    duration_ms: float,
) -> dict[str, Any]:
    """构造统一格式的 MCP 成功响应，附带时间戳与耗时元信息。"""
    return {
        "ok": True,
        "tool": tool_name,
        "data": data,
        "meta": {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "duration_ms": round(duration_ms, 2),
        },
    }


def build_error_response(
    tool_name: str,
    exc: Exception,
    duration_ms: float,
) -> dict[str, Any]:
    """构造统一格式的 MCP 异常响应，避免未捕获异常直接中断 stdio 会话。"""
    return {
        "ok": False,
        "tool": tool_name,
        "error": {
            "type": type(exc).__name__,
            "message": str(exc),
        },
        "meta": {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "duration_ms": round(duration_ms, 2),
        },
    }


def run_sync_tool(tool_name: str, operation: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """统一包装同步工具调用的计时与异常捕获。"""
    started_at = perf_counter()
    try:
        return build_success_response(tool_name, operation(), (perf_counter() - started_at) * 1000)
    except Exception as exc:
        return build_error_response(tool_name, exc, (perf_counter() - started_at) * 1000)


async def run_async_tool(
    tool_name: str,
    operation: Callable[[], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    """统一包装异步工具调用的计时与异常捕获。"""
    started_at = perf_counter()
    try:
        result = await operation()
        return build_success_response(tool_name, result, (perf_counter() - started_at) * 1000)
    except Exception as exc:
        return build_error_response(tool_name, exc, (perf_counter() - started_at) * 1000)


def parse_optional_iso_datetime(raw_timestamp: str | None) -> datetime | None:
    """将可选 ISO-8601 字符串解析为 datetime（支持结尾 'Z'）。"""
    if not raw_timestamp:
        return None
    normalized_text = raw_timestamp.strip()
    if normalized_text.endswith("Z"):
        normalized_text = normalized_text[:-1] + "+00:00"
    return datetime.fromisoformat(normalized_text)


# ----------------------------------------------------------------------
# 只读 MCP 资源（供客户端快速浏览配置目录与历史快照）
# ----------------------------------------------------------------------


@mcp.resource("radar://catalog")
def resource_catalog() -> str:
    """返回当前注册的全部信息源与专题预设。"""
    return json.dumps(get_radar_service().list_catalog(), ensure_ascii=False, indent=2)


@mcp.resource("radar://runs")
def resource_runs() -> str:
    """返回最近 20 次本地抓取快照的元信息列表。"""
    return json.dumps(get_radar_service().list_runs(limit=20), ensure_ascii=False, indent=2)


# ----------------------------------------------------------------------
# 持久化配置管理工具（会改写 config/sources.json 或 config/presets.json）
# ----------------------------------------------------------------------


@mcp.tool()
def radar_list_sources(
    enabled_only: bool = False,
    tag: str | None = None,
    source_type: str | None = None,
) -> dict[str, Any]:
    """List registered sources and reusable direction presets."""
    return run_sync_tool(
        "radar_list_sources",
        lambda: get_radar_service().list_catalog(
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

    def execute_source_mutation() -> dict[str, Any]:
        radar_service = get_radar_service()
        if action == "add":
            if not name or not source_type:
                raise ValueError("`name` and `source_type` are required when action='add'.")
            new_source = SourceEntry(
                id=source_id,
                name=name,
                type=source_type,
                enabled=True if enabled is None else enabled,
                tags=tags or [],
                params=params or {},
            )
            return radar_service.add_source(new_source, overwrite=overwrite)
        if action == "update":
            return radar_service.update_source(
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
            return radar_service.update_source(source_id, enabled=True)
        if action == "disable":
            return radar_service.update_source(source_id, enabled=False)
        if action == "remove":
            return radar_service.remove_source(source_id)
        raise ValueError(f"Unsupported action: {action!r}")

    return run_sync_tool("radar_manage_source", execute_source_mutation)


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

    def execute_preset_mutation() -> dict[str, Any]:
        radar_service = get_radar_service()
        if action == "remove":
            return radar_service.remove_preset(name)
        preset_spec = PresetSpec(
            description=description,
            hours=hours,
            sources=sources or [],
            tags=tags or [],
            exclude_sources=exclude_sources or [],
            search_query=search_query,
            search_engines=search_engines or [],
            default_filter=FilterSpec.model_validate(default_filter or {}),
        )
        return radar_service.save_preset(name, preset_spec)

    return run_sync_tool("radar_manage_preset", execute_preset_mutation)


@mcp.tool()
def radar_set_default_hours(hours: int) -> dict[str, Any]:
    """Persistently set the global default fetch time window (`default_hours`) in config/sources.json."""
    return run_sync_tool(
        "radar_set_default_hours",
        lambda: get_radar_service().set_default_hours(hours),
    )


# ----------------------------------------------------------------------
# 单次运行时工具：动态抓取、本地重筛、按需抽全文、标记已读与导出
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
    filter_fields: dict[str, Any] = {
        "sort_by": sort_by,
        "sort_desc": sort_desc,
    }
    if include_keywords:
        filter_fields["include_keywords"] = include_keywords
        filter_fields["keyword_match"] = keyword_match
    if exclude_keywords:
        filter_fields["exclude_keywords"] = exclude_keywords
    if regex:
        filter_fields["regex"] = regex
    if min_score is not None:
        filter_fields["min_score"] = min_score
    if has_comments is not None:
        filter_fields["has_comments"] = has_comments
    if only_unseen:
        filter_fields["only_unseen"] = True
    if limit is not None:
        filter_fields["limit"] = limit

    fetch_request = FetchRequest(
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
        filter=FilterSpec(**filter_fields),
        snippet_chars=snippet_chars,
        mark_seen=mark_seen,
    )
    return await run_async_tool(
        "radar_fetch",
        lambda: get_radar_service().fetch(fetch_request, quiet=True, compact=compact),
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
    filter_spec = FilterSpec(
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
        published_after=parse_optional_iso_datetime(published_after),
        published_before=parse_optional_iso_datetime(published_before),
        only_unseen=only_unseen,
        sort_by=sort_by,
        sort_desc=sort_desc,
        offset=offset,
        limit=limit,
    )
    return run_sync_tool(
        "radar_filter_run",
        lambda: get_radar_service().filter_run(
            run_id,
            filter_spec,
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
    return await run_async_tool(
        "radar_get_items",
        lambda: get_radar_service().get_items(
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
    return await run_async_tool(
        "radar_extract_url",
        lambda: get_radar_service().extract_urls(urls, max_chars=max_chars),
    )


@mcp.tool()
def radar_mark_seen(
    run_id: str = "latest",
    item_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Mark all or selected items in a run as seen for incremental deduplication."""
    return run_sync_tool(
        "radar_mark_seen",
        lambda: get_radar_service().mark_seen(run_id, item_ids),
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
    return run_sync_tool(
        "radar_export",
        lambda: get_radar_service().export_run(
            run_id,
            item_ids=item_ids,
            fmt=fmt,
            output_path=output_path,
            include_comments=include_comments,
            mark_seen=mark_seen,
        ),
    )


def main() -> None:
    """MCP Server 入口：解析工作目录参数并以 stdio 模式启动 FastMCP。"""
    argument_parser = argparse.ArgumentParser(description="Horizon Radar MCP Server (stdio)")
    argument_parser.add_argument("--workspace", default=os.environ.get("RADAR_WORKSPACE", "."))
    argument_parser.add_argument("--config-dir", default=os.environ.get("RADAR_CONFIG_DIR"))
    argument_parser.add_argument("--data-dir", default=os.environ.get("RADAR_DATA_DIR"))
    argument_parser.add_argument("--horizon-path", default=os.environ.get("HORIZON_PATH"))
    args = argument_parser.parse_args()

    configure_service(
        workspace_dir=args.workspace,
        config_dir=args.config_dir,
        data_dir=args.data_dir,
        horizon_path=args.horizon_path,
    )
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
