#!/usr/bin/env python3
"""Horizon Radar 命令行入口（同时适合人类终端阅读与 AI 助理 `--json` 结构化调用）。

命令按影响范围严格分成两类：
- 持久化配置管理（改写 config/）：`radar sources ...`、`radar presets ...`、`radar config ...`
- 单次运行时操作（绝不改配置）：`radar fetch`、`radar filter`、`radar items`、`radar extract`、`radar export`
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from typing import Any

from radar_core import __version__
from radar_core.models import FetchRequest, FilterSpec, PresetSpec, SourceEntry
from radar_core.service import RadarService


def split_comma_separated_values(raw_values: list[str] | None) -> list[str]:
    """将可重复传入且支持逗号分隔的命令行参数统一拆解为去空白字符串列表。"""
    parsed_values: list[str] = []
    for raw_entry in raw_values or []:
        for segment in raw_entry.split(","):
            cleaned_segment = segment.strip()
            if cleaned_segment:
                parsed_values.append(cleaned_segment)
    return parsed_values


def parse_iso_datetime(raw_timestamp: str | None) -> datetime | None:
    """解析 ISO-8601 时间字符串（兼容结尾的 UTC 简写 'Z'）。"""
    if not raw_timestamp:
        return None
    normalized_text = raw_timestamp.strip()
    if normalized_text.endswith("Z"):
        normalized_text = normalized_text[:-1] + "+00:00"
    return datetime.fromisoformat(normalized_text)


def add_json_output_flag(subparser: argparse.ArgumentParser) -> None:
    """在子命令上挂载 `--json` 开关，允许写在主命令或子命令任意位置。"""
    subparser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit clean structured JSON to stdout (recommended for AI assistants)",
    )


def add_filter_arguments(
    subparser: argparse.ArgumentParser,
    *,
    include_source_filters: bool = True,
) -> None:
    """为 fetch / filter / export 共用的确定性过滤、排序与分页参数注册选项。"""
    if include_source_filters:
        subparser.add_argument(
            "--filter-sources",
            action="append",
            default=[],
            help="Filter items by source_id/name (comma-separated or repeatable)",
        )
        subparser.add_argument(
            "--filter-exclude-sources",
            action="append",
            default=[],
            help="Exclude items from source_id/name",
        )
        subparser.add_argument(
            "--filter-types",
            action="append",
            default=[],
            help="Filter by source_type (e.g. hackernews,rss,telegram)",
        )
        subparser.add_argument(
            "--filter-tags",
            action="append",
            default=[],
            help="Filter items by tag",
        )
        subparser.add_argument(
            "--tags-match",
            choices=["any", "all"],
            default="any",
            help="Tag matching mode (default: any)",
        )

    subparser.add_argument(
        "--include",
        action="append",
        default=[],
        help="Include keywords (comma-separated or repeatable)",
    )
    subparser.add_argument(
        "--keyword-match",
        choices=["any", "all"],
        default="any",
        help="Keyword matching mode (default: any)",
    )
    subparser.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="Exclude keywords (comma-separated or repeatable)",
    )
    subparser.add_argument(
        "--regex",
        default=None,
        help="Case-insensitive regex matched against title/content",
    )
    subparser.add_argument(
        "--search-in-comments",
        action="store_true",
        help="Also match keywords/regex inside comments",
    )
    subparser.add_argument(
        "--min-score",
        type=int,
        default=None,
        help="Minimum community score (e.g. Hacker News points)",
    )

    comments_filter_group = subparser.add_mutually_exclusive_group()
    comments_filter_group.add_argument(
        "--has-comments",
        dest="has_comments",
        action="store_true",
        default=None,
        help="Keep only items with comments",
    )
    comments_filter_group.add_argument(
        "--no-comments-only",
        dest="has_comments",
        action="store_false",
        help="Keep only items without comments",
    )

    subparser.add_argument(
        "--published-after",
        default=None,
        help="ISO-8601 UTC lower bound for published_at",
    )
    subparser.add_argument(
        "--published-before",
        default=None,
        help="ISO-8601 UTC upper bound for published_at",
    )
    subparser.add_argument(
        "--only-unseen",
        action="store_true",
        help="Exclude items already recorded in data/state/seen.json",
    )
    subparser.add_argument(
        "--sort",
        choices=["published_at", "score", "comments", "source"],
        default=None,
        help="Sort key",
    )
    subparser.add_argument(
        "--asc",
        action="store_true",
        help="Sort ascending instead of descending",
    )
    subparser.add_argument(
        "--offset",
        type=int,
        default=0,
        help="Pagination offset (default: 0)",
    )
    subparser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum items to return",
    )


def build_filter_spec_from_args(
    args: argparse.Namespace,
    *,
    include_source_filters: bool = True,
) -> FilterSpec:
    """仅把命令行中显式传入的过滤参数组装为 FilterSpec，保留未传入字段的默认状态以便与专题合并。"""
    filter_fields: dict[str, Any] = {}
    if include_source_filters:
        filter_sources = split_comma_separated_values(getattr(args, "filter_sources", None))
        filter_exclude_sources = split_comma_separated_values(
            getattr(args, "filter_exclude_sources", None)
        )
        filter_source_types = split_comma_separated_values(getattr(args, "filter_types", None))
        filter_tags = split_comma_separated_values(getattr(args, "filter_tags", None))
        if filter_sources:
            filter_fields["sources"] = filter_sources
        if filter_exclude_sources:
            filter_fields["exclude_sources"] = filter_exclude_sources
        if filter_source_types:
            filter_fields["source_types"] = filter_source_types
        if filter_tags:
            filter_fields["tags"] = filter_tags
            filter_fields["tags_match"] = args.tags_match

    include_keywords = split_comma_separated_values(args.include)
    exclude_keywords = split_comma_separated_values(args.exclude)
    if include_keywords:
        filter_fields["include_keywords"] = include_keywords
        filter_fields["keyword_match"] = args.keyword_match
    if exclude_keywords:
        filter_fields["exclude_keywords"] = exclude_keywords
    if args.regex:
        filter_fields["regex"] = args.regex
    if args.search_in_comments:
        filter_fields["search_in_comments"] = True
    if args.min_score is not None:
        filter_fields["min_score"] = args.min_score
    if args.has_comments is not None:
        filter_fields["has_comments"] = args.has_comments
    if args.published_after:
        filter_fields["published_after"] = parse_iso_datetime(args.published_after)
    if args.published_before:
        filter_fields["published_before"] = parse_iso_datetime(args.published_before)
    if args.only_unseen:
        filter_fields["only_unseen"] = True
    if args.sort is not None:
        filter_fields["sort_by"] = args.sort
    if args.asc:
        filter_fields["sort_desc"] = False
    if args.offset:
        filter_fields["offset"] = args.offset
    if args.limit is not None:
        filter_fields["limit"] = args.limit
    return FilterSpec(**filter_fields)


def build_parser() -> argparse.ArgumentParser:
    """构建完整的 `radar` 命令行参数解析树。"""
    root_parser = argparse.ArgumentParser(
        prog="radar",
        description="Horizon Radar — zero-AI multi-source reader & filter engine for AI assistants",
    )
    root_parser.add_argument("--version", action="version", version=f"horizon-radar {__version__}")
    root_parser.add_argument(
        "--workspace",
        default=".",
        help="Workspace directory containing config/ and data/ (default: .)",
    )
    root_parser.add_argument(
        "--config-dir",
        default=None,
        help="Override config directory (default: <workspace>/config)",
    )
    root_parser.add_argument(
        "--data-dir",
        default=None,
        help="Override runtime data directory (default: <workspace>/data)",
    )
    root_parser.add_argument(
        "--horizon-path",
        default=None,
        help="Optional local Thysrael/Horizon checkout path",
    )
    root_parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        default=False,
        help="Emit JSON output to stdout",
    )

    command_subparsers = root_parser.add_subparsers(dest="command", required=True)

    # ------------------------------------------------------------------
    # 持久化配置管理：信息源（config/sources.json）
    # ------------------------------------------------------------------
    sources_parser = command_subparsers.add_parser(
        "sources",
        help="Persistently view or manage config/sources.json",
    )
    sources_subparsers = sources_parser.add_subparsers(dest="sources_cmd", required=True)

    list_sources_parser = sources_subparsers.add_parser("list", help="List registered sources")
    list_sources_parser.add_argument("--enabled-only", action="store_true")
    list_sources_parser.add_argument("--tag", default=None)
    list_sources_parser.add_argument("--type", dest="source_type", default=None)
    add_json_output_flag(list_sources_parser)

    add_source_parser = sources_subparsers.add_parser(
        "add",
        help="Persistently add a new source to config/sources.json",
    )
    add_source_parser.add_argument("--id", required=True, help="Unique slug ID (e.g. rss-anthropic)")
    add_source_parser.add_argument("--name", required=True, help="Display name")
    add_source_parser.add_argument(
        "--type",
        dest="source_type",
        required=True,
        choices=[
            "rss",
            "hackernews",
            "telegram",
            "google_news",
            "gdelt",
            "github",
            "reddit",
            "twitter",
            "openbb",
        ],
    )
    add_source_parser.add_argument("--tags", action="append", default=[], help="Comma-separated tags")
    add_source_parser.add_argument("--disabled", action="store_true", help="Add source in disabled state")
    add_source_parser.add_argument("--params", default="{}", help="JSON object of scraper params")
    add_source_parser.add_argument("--url", default=None, help="Shortcut for params.url (RSS)")
    add_source_parser.add_argument("--channel", default=None, help="Shortcut for params.channel (Telegram)")
    add_source_parser.add_argument("--query", default=None, help="Shortcut for params.query (Google News/GDELT)")
    add_source_parser.add_argument(
        "--content-extractor",
        default=None,
        help="Shortcut for params.content_extractor (e.g. trafilatura)",
    )
    add_source_parser.add_argument("--overwrite", action="store_true", help="Replace existing source with same ID")
    add_json_output_flag(add_source_parser)

    update_source_parser = sources_subparsers.add_parser(
        "update",
        help="Persistently update an existing source",
    )
    update_source_parser.add_argument("id", help="Source ID to update")
    update_source_parser.add_argument("--name", default=None)
    enable_toggle_group = update_source_parser.add_mutually_exclusive_group()
    enable_toggle_group.add_argument("--enable", dest="enabled", action="store_true", default=None)
    enable_toggle_group.add_argument("--disable", dest="enabled", action="store_false")
    update_source_parser.add_argument("--tags", action="append", default=None, help="Replace tags completely")
    update_source_parser.add_argument("--add-tags", action="append", default=[], help="Append tags")
    update_source_parser.add_argument("--remove-tags", action="append", default=[], help="Remove tags")
    update_source_parser.add_argument(
        "--params",
        default=None,
        help="JSON object merged into params (or replaces with --replace-params)",
    )
    update_source_parser.add_argument("--replace-params", action="store_true")
    add_json_output_flag(update_source_parser)

    enable_source_parser = sources_subparsers.add_parser("enable", help="Persistently enable a source")
    enable_source_parser.add_argument("id")
    add_json_output_flag(enable_source_parser)

    disable_source_parser = sources_subparsers.add_parser("disable", help="Persistently disable a source")
    disable_source_parser.add_argument("id")
    add_json_output_flag(disable_source_parser)

    remove_source_parser = sources_subparsers.add_parser("remove", help="Persistently remove a source")
    remove_source_parser.add_argument("id")
    add_json_output_flag(remove_source_parser)

    # ------------------------------------------------------------------
    # 持久化配置管理：专题预设（config/presets.json）
    # ------------------------------------------------------------------
    presets_parser = command_subparsers.add_parser(
        "presets",
        help="Persistently view or manage config/presets.json",
    )
    presets_subparsers = presets_parser.add_subparsers(dest="presets_cmd", required=True)

    list_presets_parser = presets_subparsers.add_parser("list", help="List saved direction presets")
    add_json_output_flag(list_presets_parser)

    save_preset_parser = presets_subparsers.add_parser("save", help="Persistently create or update a preset")
    save_preset_parser.add_argument("name", help="Preset name (e.g. ai-agent-watch)")
    save_preset_parser.add_argument("--description", default="")
    save_preset_parser.add_argument(
        "--hours",
        type=int,
        default=None,
        help="Explicit hours for this preset (omit to inherit global default_hours)",
    )
    save_preset_parser.add_argument("--sources", action="append", default=[])
    save_preset_parser.add_argument("--tags", action="append", default=[])
    save_preset_parser.add_argument("--exclude-sources", action="append", default=[])
    save_preset_parser.add_argument("--search", default=None, help="Default dynamic search query")
    save_preset_parser.add_argument("--search-engines", action="append", default=[], help="google_news,gdelt,twitter")
    save_preset_parser.add_argument("--default-filter", default="{}", help="JSON object for FilterSpec")
    add_json_output_flag(save_preset_parser)

    remove_preset_parser = presets_subparsers.add_parser("remove", help="Persistently remove a preset")
    remove_preset_parser.add_argument("name")
    add_json_output_flag(remove_preset_parser)

    # ------------------------------------------------------------------
    # 持久化配置管理：全局默认时间窗（config/sources.json）
    # ------------------------------------------------------------------
    config_parser = command_subparsers.add_parser(
        "config",
        help="Persistently view or update global settings in config/sources.json",
    )
    config_subparsers = config_parser.add_subparsers(dest="config_cmd", required=True)

    show_config_parser = config_subparsers.add_parser(
        "show",
        help="Show global config (including default_hours)",
    )
    add_json_output_flag(show_config_parser)

    set_hours_parser = config_subparsers.add_parser(
        "set-hours",
        help="Persistently set global default fetch window (hours)",
    )
    set_hours_parser.add_argument("hours", type=int, help="Default time window in hours (e.g. 24 for daily)")
    add_json_output_flag(set_hours_parser)

    # ------------------------------------------------------------------
    # 单次运行时命令（只操作本地 data/，绝不改写 config/）
    # ------------------------------------------------------------------
    fetch_parser = command_subparsers.add_parser(
        "fetch",
        help="One-off dynamic fetch + code-level filter (caches snapshot locally)",
    )
    fetch_parser.add_argument("--preset", default=None, help="Use a saved direction preset as base")
    fetch_parser.add_argument("--sources", action="append", default=[], help="Explicit source IDs (comma-separated or repeatable)")
    fetch_parser.add_argument("--tags", action="append", default=[], help="Select enabled sources matching tags")
    fetch_parser.add_argument("--exclude-sources", action="append", default=[], help="Exclude specific source IDs for this run")
    fetch_parser.add_argument("--rss-url", action="append", default=[], help="Ad-hoc one-off RSS URL(s) without saving to config")
    fetch_parser.add_argument("--search", default=None, help="Dynamic one-off search query (runs Google News / GDELT / X)")
    fetch_parser.add_argument("--search-engines", action="append", default=[], help="Engines for --search: google_news,gdelt,twitter (default: google_news)")
    fetch_parser.add_argument("--search-lang", default="en", help="Language for Google News search (default: en)")
    fetch_parser.add_argument("--search-country", default="US", help="Country for Google News search (default: US)")
    fetch_parser.add_argument("--search-max", type=int, default=30, help="Max results per dynamic search engine (default: 30)")
    fetch_parser.add_argument("--hours", type=int, default=None, help="Time window in hours (default: preset or 24)")
    add_filter_arguments(fetch_parser, include_source_filters=True)
    fetch_parser.add_argument("--snippet-chars", type=int, default=200, help="Snippet length in compact mode (default: 200)")
    fetch_parser.add_argument("--full", action="store_true", help="Return full item bodies instead of compact manifest")
    fetch_parser.add_argument("--extract-fulltext", action="store_true", help="Extract article fulltext during fetch (slower)")
    fetch_parser.add_argument("--mark-seen", action="store_true", help="Mark returned items as seen after fetching")
    add_json_output_flag(fetch_parser)

    filter_parser = command_subparsers.add_parser(
        "filter",
        help="Re-filter a cached run snapshot with new criteria (zero network calls)",
    )
    filter_parser.add_argument("run_id", help="Run ID or 'latest'")
    add_filter_arguments(filter_parser, include_source_filters=True)
    filter_parser.add_argument("--snippet-chars", type=int, default=200)
    filter_parser.add_argument("--full", action="store_true")
    add_json_output_flag(filter_parser)

    items_parser = command_subparsers.add_parser(
        "items",
        help="Inspect full details/comments for specific item IDs from a cached run",
    )
    items_parser.add_argument("run_id", help="Run ID or 'latest'")
    items_parser.add_argument("--ids", action="append", required=True, help="Item IDs (comma-separated or repeatable)")
    items_parser.add_argument(
        "--extract-fulltext",
        action="store_true",
        help="Fetch full article text via trafilatura when content is missing/short",
    )
    items_parser.add_argument("--force-extract", action="store_true", help="Re-extract fulltext even if item already has content")
    items_parser.add_argument("--no-comments", action="store_true", help="Omit comments from output")
    items_parser.add_argument("--max-chars", type=int, default=None, help="Optional max characters per item content")
    add_json_output_flag(items_parser)

    extract_parser = command_subparsers.add_parser(
        "extract",
        help="On-demand clean article text extraction for arbitrary URL(s)",
    )
    extract_parser.add_argument("urls", nargs="+", help="One or more webpage URLs")
    extract_parser.add_argument("--max-chars", type=int, default=None)
    add_json_output_flag(extract_parser)

    runs_parser = command_subparsers.add_parser("runs", help="Inspect cached local fetch runs")
    runs_subparsers = runs_parser.add_subparsers(dest="runs_cmd", required=True)
    list_runs_parser = runs_subparsers.add_parser("list", help="List recent run snapshots")
    list_runs_parser.add_argument("--limit", type=int, default=20)
    add_json_output_flag(list_runs_parser)

    seen_parser = command_subparsers.add_parser(
        "seen",
        help="Manage incremental deduplication state (data/state/seen.json)",
    )
    seen_subparsers = seen_parser.add_subparsers(dest="seen_cmd", required=True)
    mark_seen_parser = seen_subparsers.add_parser("mark", help="Mark all or selected items in a run as seen")
    mark_seen_parser.add_argument("run_id", help="Run ID or 'latest'")
    mark_seen_parser.add_argument("--ids", action="append", default=[], help="Optional subset of item IDs")
    add_json_output_flag(mark_seen_parser)
    seen_stats_parser = seen_subparsers.add_parser("stats", help="Show seen-state statistics")
    add_json_output_flag(seen_stats_parser)
    clear_seen_parser = seen_subparsers.add_parser("clear", help="Reset seen state")
    add_json_output_flag(clear_seen_parser)

    export_parser = command_subparsers.add_parser(
        "export",
        help="Export raw items to a local Markdown or JSON file",
    )
    export_parser.add_argument("run_id", help="Run ID or 'latest'")
    export_parser.add_argument("--ids", action="append", default=[], help="Optional subset of item IDs")
    add_filter_arguments(export_parser, include_source_filters=True)
    export_parser.add_argument("--format", dest="fmt", choices=["md", "json", "compact-json"], default="md")
    export_parser.add_argument("-o", "--output", default=None, help="Output file path (default: <data-dir>/exports/...)")
    export_parser.add_argument("--no-comments", action="store_true", help="Omit comments in Markdown export")
    export_parser.add_argument("--mark-seen", action="store_true", help="Mark exported items as seen")
    add_json_output_flag(export_parser)

    return root_parser


def render_human_readable_output(view_key: str, data: dict[str, Any]) -> None:
    """在未传 `--json` 时，以人类易读的排版把执行结果打印到终端。"""
    if view_key == "sources_list":
        print(
            f"Sources ({data['source_count']}) from {data['config_dir']} "
            f"(default_hours={data.get('default_hours', 24)}h):"
        )
        for source in data["sources"]:
            status_label = "ON " if source["enabled"] else "OFF"
            tags_text = ",".join(source["tags"])
            print(
                f"  [{status_label}] {source['id']:<22} ({source['type']:<11}) "
                f"{source['name']}  tags=[{tags_text}]"
            )
    elif view_key == "presets_list":
        global_default_hours = data.get("default_hours", 24)
        print(f"Presets ({data['preset_count']}) (global default_hours={global_default_hours}h):")
        for preset_name, preset_spec in data["presets"].items():
            hours_label = (
                f"{preset_spec['hours']}h"
                if preset_spec.get("hours") is not None
                else f"default:{global_default_hours}h"
            )
            print(f"  - {preset_name:<14} ({hours_label}) {preset_spec['description']}")
    elif view_key in {"fetch", "filter"}:
        run_meta = data["meta"]
        filter_stats = data["filter_stats"]
        print(
            f"Run {data['run_id']} | status={run_meta['status']} | "
            f"fetched={run_meta['deduped_count']} | matched={filter_stats['after_filter']} | "
            f"returned={data['returned_count']}"
        )
        for item_index, item in enumerate(data["items"], 1):
            score_badge = f" ★{item['score']}" if item.get("score") is not None else ""
            comments_badge = f" 💬{item['comment_count']}" if item.get("comment_count") else ""
            x_links_badge = f" [X:{item['x_link_count']}]" if item.get("x_link_count") else ""
            seen_badge = " [seen]" if item.get("seen") else ""
            print(
                f"  {item_index:>2}. [{item['source_id']}] "
                f"{item['title']}{score_badge}{comments_badge}{x_links_badge}{seen_badge}"
            )
            print(f"      id={item['id']} | {item['url']}")
            if item.get("snippet"):
                print(f"      {item['snippet']}")
    elif view_key == "items":
        print(f"Run {data['run_id']} | found {data['found']}/{data['requested']} items")
        for item in data["items"]:
            print(f"\n=== {item['title']} ===")
            print(f"ID: {item['id']} | Source: {item['source_id']} | URL: {item['url']}")
            if item.get("content"):
                print(item["content"])
            if item.get("comments"):
                print(f"\nComments ({len(item['comments'])}):")
                for comment in item["comments"]:
                    print(f"  - {comment.get('author') or 'anon'}: {comment['text']}")
    elif view_key == "runs_list":
        print(f"Recent runs ({data['count']}):")
        for run_record in data["runs"]:
            print(
                f"  - {run_record['run_id']} | {run_record['fetched_at']} | {run_record['status']} | "
                f"{run_record['deduped_count']} items | preset={run_record.get('preset')} | "
                f"search={run_record.get('search_query')}"
            )
    else:
        print(json.dumps(data, ensure_ascii=False, indent=2))


def has_any_filter_argument(args: argparse.Namespace) -> bool:
    """判断 export 等命令是否显式传入了任意过滤/排序/分页选项。"""
    return any(
        [
            split_comma_separated_values(getattr(args, "filter_sources", None)),
            split_comma_separated_values(getattr(args, "filter_exclude_sources", None)),
            split_comma_separated_values(getattr(args, "filter_types", None)),
            split_comma_separated_values(getattr(args, "filter_tags", None)),
            split_comma_separated_values(getattr(args, "include", None)),
            split_comma_separated_values(getattr(args, "exclude", None)),
            getattr(args, "regex", None),
            getattr(args, "min_score", None) is not None,
            getattr(args, "has_comments", None) is not None,
            getattr(args, "published_after", None),
            getattr(args, "published_before", None),
            getattr(args, "only_unseen", False),
            getattr(args, "sort", None) is not None,
            getattr(args, "asc", False),
            getattr(args, "offset", 0) > 0,
            getattr(args, "limit", None) is not None,
        ]
    )


def main(argv: list[str] | None = None) -> None:
    """CLI 主入口：解析参数、分发到 RadarService 并按需输出 JSON 或可读文本。"""
    parser = build_parser()
    args = parser.parse_args(argv)
    output_as_json = bool(getattr(args, "as_json", False))

    radar_service = RadarService(
        workspace_dir=args.workspace,
        config_dir=args.config_dir,
        data_dir=args.data_dir,
        horizon_path=args.horizon_path,
    )

    try:
        render_view_key = args.command

        if args.command == "sources":
            if args.sources_cmd == "list":
                result = radar_service.list_catalog(
                    enabled_only=args.enabled_only,
                    tag=args.tag,
                    source_type=args.source_type,
                )
                render_view_key = "sources_list"
            elif args.sources_cmd == "add":
                source_params = json.loads(args.params)
                if args.url:
                    source_params["url"] = args.url
                if args.channel:
                    source_params["channel"] = args.channel
                if args.query:
                    source_params["query"] = args.query
                if args.content_extractor:
                    source_params["content_extractor"] = args.content_extractor
                new_source = SourceEntry(
                    id=args.id,
                    name=args.name,
                    type=args.source_type,
                    enabled=not args.disabled,
                    tags=split_comma_separated_values(args.tags),
                    params=source_params,
                )
                result = radar_service.add_source(new_source, overwrite=args.overwrite)
            elif args.sources_cmd == "update":
                updated_params = json.loads(args.params) if args.params is not None else None
                updated_tags = (
                    split_comma_separated_values(args.tags) if args.tags is not None else None
                )
                result = radar_service.update_source(
                    args.id,
                    name=args.name,
                    enabled=args.enabled,
                    tags=updated_tags,
                    add_tags=split_comma_separated_values(args.add_tags),
                    remove_tags=split_comma_separated_values(args.remove_tags),
                    params=updated_params,
                    merge_params=not args.replace_params,
                )
            elif args.sources_cmd == "enable":
                result = radar_service.update_source(args.id, enabled=True)
            elif args.sources_cmd == "disable":
                result = radar_service.update_source(args.id, enabled=False)
            elif args.sources_cmd == "remove":
                result = radar_service.remove_source(args.id)
            else:
                parser.error(f"Unknown sources subcommand: {args.sources_cmd}")

        elif args.command == "presets":
            if args.presets_cmd == "list":
                result = radar_service.list_catalog()
                render_view_key = "presets_list"
            elif args.presets_cmd == "save":
                default_filter = FilterSpec.model_validate(json.loads(args.default_filter))
                preset_spec = PresetSpec(
                    description=args.description,
                    hours=args.hours,
                    sources=split_comma_separated_values(args.sources),
                    tags=split_comma_separated_values(args.tags),
                    exclude_sources=split_comma_separated_values(args.exclude_sources),
                    search_query=args.search,
                    search_engines=split_comma_separated_values(args.search_engines),
                    default_filter=default_filter,
                )
                result = radar_service.save_preset(args.name, preset_spec)
            elif args.presets_cmd == "remove":
                result = radar_service.remove_preset(args.name)
            else:
                parser.error(f"Unknown presets subcommand: {args.presets_cmd}")

        elif args.command == "config":
            if args.config_cmd == "show":
                result = radar_service.get_config()
            elif args.config_cmd == "set-hours":
                result = radar_service.set_default_hours(args.hours)
            else:
                parser.error(f"Unknown config subcommand: {args.config_cmd}")

        elif args.command == "fetch":
            selected_engines = split_comma_separated_values(args.search_engines) or ["google_news"]
            fetch_request = FetchRequest(
                preset=args.preset,
                sources=split_comma_separated_values(args.sources),
                tags=split_comma_separated_values(args.tags),
                exclude_sources=split_comma_separated_values(args.exclude_sources),
                adhoc_rss_urls=list(args.rss_url),
                search_query=args.search,
                search_engines=selected_engines,
                search_language=args.search_lang,
                search_country=args.search_country,
                search_max_results=args.search_max,
                hours=args.hours,
                filter=build_filter_spec_from_args(args),
                snippet_chars=args.snippet_chars,
                extract_fulltext=args.extract_fulltext,
                mark_seen=args.mark_seen,
            )
            result = asyncio.run(
                radar_service.fetch(fetch_request, quiet=output_as_json, compact=not args.full)
            )

        elif args.command == "filter":
            filter_spec = build_filter_spec_from_args(args)
            result = radar_service.filter_run(
                args.run_id,
                filter_spec,
                compact=not args.full,
                snippet_chars=args.snippet_chars,
            )

        elif args.command == "items":
            result = asyncio.run(
                radar_service.get_items(
                    args.run_id,
                    split_comma_separated_values(args.ids),
                    extract_fulltext=args.extract_fulltext,
                    force_extract=args.force_extract,
                    include_comments=not args.no_comments,
                    max_content_chars=args.max_chars,
                )
            )

        elif args.command == "extract":
            result = asyncio.run(
                radar_service.extract_urls(args.urls, max_chars=args.max_chars)
            )

        elif args.command == "runs":
            result = radar_service.list_runs(limit=args.limit)
            render_view_key = "runs_list"

        elif args.command == "seen":
            if args.seen_cmd == "mark":
                result = radar_service.mark_seen(
                    args.run_id,
                    split_comma_separated_values(args.ids) or None,
                )
            elif args.seen_cmd == "stats":
                result = radar_service.seen_stats()
            elif args.seen_cmd == "clear":
                result = radar_service.clear_seen()
            else:
                parser.error(f"Unknown seen subcommand: {args.seen_cmd}")

        elif args.command == "export":
            filter_spec = (
                build_filter_spec_from_args(args) if has_any_filter_argument(args) else None
            )
            result = radar_service.export_run(
                args.run_id,
                item_ids=split_comma_separated_values(args.ids) or None,
                filter_spec=filter_spec,
                fmt=args.fmt,
                output_path=args.output,
                include_comments=not args.no_comments,
                mark_seen=args.mark_seen,
            )
        else:
            parser.error(f"Unknown command: {args.command}")

    except Exception as exc:
        if output_as_json:
            error_payload = {
                "ok": False,
                "error": {"type": type(exc).__name__, "message": str(exc)},
            }
            print(json.dumps(error_payload, ensure_ascii=False, indent=2))
        else:
            print(f"Error ({type(exc).__name__}): {exc}", file=sys.stderr)
        sys.exit(1)

    if output_as_json:
        print(json.dumps({"ok": True, "data": result}, ensure_ascii=False, indent=2))
    else:
        render_human_readable_output(render_view_key, result)


if __name__ == "__main__":
    main()
