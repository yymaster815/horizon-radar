#!/usr/bin/env python3
"""Machine- and human-friendly CLI for horizon-radar (zero LLM calls).

Strictly separates:
- Persistent catalog mutations (`radar sources ...`, `radar presets ...`)
- One-off runtime operations (`radar fetch`, `radar filter`, `radar items`, `radar extract`, `radar export`)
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


def _split_csv(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for raw in values or []:
        for part in raw.split(","):
            cleaned = part.strip()
            if cleaned:
                out.append(cleaned)
    return out


def _parse_iso_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    return datetime.fromisoformat(text)


def _add_json_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit clean structured JSON to stdout (recommended for AI assistants)",
    )


def _add_filter_flags(parser: argparse.ArgumentParser, *, include_source_filters: bool = True) -> None:
    if include_source_filters:
        parser.add_argument("--filter-sources", action="append", default=[], help="Filter items by source_id/name (comma-separated or repeatable)")
        parser.add_argument("--filter-exclude-sources", action="append", default=[], help="Exclude items from source_id/name")
        parser.add_argument("--filter-types", action="append", default=[], help="Filter by source_type (e.g. hackernews,rss,telegram)")
        parser.add_argument("--filter-tags", action="append", default=[], help="Filter items by tag")
        parser.add_argument("--tags-match", choices=["any", "all"], default="any", help="Tag matching mode (default: any)")
    parser.add_argument("--include", action="append", default=[], help="Include keywords (comma-separated or repeatable)")
    parser.add_argument("--keyword-match", choices=["any", "all"], default="any", help="Keyword matching mode (default: any)")
    parser.add_argument("--exclude", action="append", default=[], help="Exclude keywords (comma-separated or repeatable)")
    parser.add_argument("--regex", default=None, help="Case-insensitive regex matched against title/content")
    parser.add_argument("--search-in-comments", action="store_true", help="Also match keywords/regex inside comments")
    parser.add_argument("--min-score", type=int, default=None, help="Minimum community score (e.g. Hacker News points)")
    comment_group = parser.add_mutually_exclusive_group()
    comment_group.add_argument("--has-comments", dest="has_comments", action="store_true", default=None, help="Keep only items with comments")
    comment_group.add_argument("--no-comments-only", dest="has_comments", action="store_false", help="Keep only items without comments")
    parser.add_argument("--published-after", default=None, help="ISO-8601 UTC lower bound for published_at")
    parser.add_argument("--published-before", default=None, help="ISO-8601 UTC upper bound for published_at")
    parser.add_argument("--only-unseen", action="store_true", help="Exclude items already recorded in data/state/seen.json")
    parser.add_argument("--sort", choices=["published_at", "score", "comments", "source"], default=None, help="Sort key")
    parser.add_argument("--asc", action="store_true", help="Sort ascending instead of descending")
    parser.add_argument("--offset", type=int, default=0, help="Pagination offset (default: 0)")
    parser.add_argument("--limit", type=int, default=None, help="Maximum items to return")


def _build_filter_spec(args: argparse.Namespace, *, include_source_filters: bool = True) -> FilterSpec:
    kwargs: dict[str, Any] = {}
    if include_source_filters:
        sources = _split_csv(getattr(args, "filter_sources", None))
        exclude_sources = _split_csv(getattr(args, "filter_exclude_sources", None))
        source_types = _split_csv(getattr(args, "filter_types", None))
        tags = _split_csv(getattr(args, "filter_tags", None))
        if sources:
            kwargs["sources"] = sources
        if exclude_sources:
            kwargs["exclude_sources"] = exclude_sources
        if source_types:
            kwargs["source_types"] = source_types
        if tags:
            kwargs["tags"] = tags
            kwargs["tags_match"] = args.tags_match

    inc = _split_csv(args.include)
    exc = _split_csv(args.exclude)
    if inc:
        kwargs["include_keywords"] = inc
        kwargs["keyword_match"] = args.keyword_match
    if exc:
        kwargs["exclude_keywords"] = exc
    if args.regex:
        kwargs["regex"] = args.regex
    if args.search_in_comments:
        kwargs["search_in_comments"] = True
    if args.min_score is not None:
        kwargs["min_score"] = args.min_score
    if args.has_comments is not None:
        kwargs["has_comments"] = args.has_comments
    if args.published_after:
        kwargs["published_after"] = _parse_iso_dt(args.published_after)
    if args.published_before:
        kwargs["published_before"] = _parse_iso_dt(args.published_before)
    if args.only_unseen:
        kwargs["only_unseen"] = True
    if args.sort is not None:
        kwargs["sort_by"] = args.sort
    if args.asc:
        kwargs["sort_desc"] = False
    if args.offset:
        kwargs["offset"] = args.offset
    if args.limit is not None:
        kwargs["limit"] = args.limit
    return FilterSpec(**kwargs)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="radar",
        description="Horizon Radar — zero-AI multi-source reader & filter engine for AI assistants",
    )
    parser.add_argument("--version", action="version", version=f"horizon-radar {__version__}")
    parser.add_argument("--workspace", default=".", help="Workspace directory containing config/ and data/ (default: .)")
    parser.add_argument("--config-dir", default=None, help="Override config directory (default: <workspace>/config)")
    parser.add_argument("--data-dir", default=None, help="Override runtime data directory (default: <workspace>/data)")
    parser.add_argument("--horizon-path", default=None, help="Optional local Thysrael/Horizon checkout path")
    parser.add_argument("--json", dest="as_json", action="store_true", default=False, help="Emit JSON output to stdout")

    sub = parser.add_subparsers(dest="command", required=True)

    # ------------------------------------------------------------------
    # Persistent management: sources
    # ------------------------------------------------------------------
    p_sources = sub.add_parser("sources", help="Persistently view or manage config/sources.json")
    s_sub = p_sources.add_subparsers(dest="sources_cmd", required=True)

    p_s_list = s_sub.add_parser("list", help="List registered sources")
    p_s_list.add_argument("--enabled-only", action="store_true")
    p_s_list.add_argument("--tag", default=None)
    p_s_list.add_argument("--type", dest="source_type", default=None)
    _add_json_flag(p_s_list)

    p_s_add = s_sub.add_parser("add", help="Persistently add a new source to config/sources.json")
    p_s_add.add_argument("--id", required=True, help="Unique slug ID (e.g. rss-anthropic)")
    p_s_add.add_argument("--name", required=True, help="Display name")
    p_s_add.add_argument(
        "--type",
        dest="source_type",
        required=True,
        choices=["rss", "hackernews", "telegram", "google_news", "gdelt", "github", "reddit", "twitter", "openbb"],
    )
    p_s_add.add_argument("--tags", action="append", default=[], help="Comma-separated tags")
    p_s_add.add_argument("--disabled", action="store_true", help="Add source in disabled state")
    p_s_add.add_argument("--params", default="{}", help="JSON object of scraper params")
    p_s_add.add_argument("--url", default=None, help="Shortcut for params.url (RSS)")
    p_s_add.add_argument("--channel", default=None, help="Shortcut for params.channel (Telegram)")
    p_s_add.add_argument("--query", default=None, help="Shortcut for params.query (Google News/GDELT)")
    p_s_add.add_argument("--content-extractor", default=None, help="Shortcut for params.content_extractor (e.g. trafilatura)")
    p_s_add.add_argument("--overwrite", action="store_true", help="Replace existing source with same ID")
    _add_json_flag(p_s_add)

    p_s_upd = s_sub.add_parser("update", help="Persistently update an existing source")
    p_s_upd.add_argument("id", help="Source ID to update")
    p_s_upd.add_argument("--name", default=None)
    en_grp = p_s_upd.add_mutually_exclusive_group()
    en_grp.add_argument("--enable", dest="enabled", action="store_true", default=None)
    en_grp.add_argument("--disable", dest="enabled", action="store_false")
    p_s_upd.add_argument("--tags", action="append", default=None, help="Replace tags completely")
    p_s_upd.add_argument("--add-tags", action="append", default=[], help="Append tags")
    p_s_upd.add_argument("--remove-tags", action="append", default=[], help="Remove tags")
    p_s_upd.add_argument("--params", default=None, help="JSON object merged into params (or replaces with --replace-params)")
    p_s_upd.add_argument("--replace-params", action="store_true")
    _add_json_flag(p_s_upd)

    p_s_en = s_sub.add_parser("enable", help="Persistently enable a source")
    p_s_en.add_argument("id")
    _add_json_flag(p_s_en)

    p_s_dis = s_sub.add_parser("disable", help="Persistently disable a source")
    p_s_dis.add_argument("id")
    _add_json_flag(p_s_dis)

    p_s_rm = s_sub.add_parser("remove", help="Persistently remove a source")
    p_s_rm.add_argument("id")
    _add_json_flag(p_s_rm)

    # ------------------------------------------------------------------
    # Persistent management: presets
    # ------------------------------------------------------------------
    p_presets = sub.add_parser("presets", help="Persistently view or manage config/presets.json")
    pr_sub = p_presets.add_subparsers(dest="presets_cmd", required=True)

    p_pr_list = pr_sub.add_parser("list", help="List saved direction presets")
    _add_json_flag(p_pr_list)

    p_pr_save = pr_sub.add_parser("save", help="Persistently create or update a preset")
    p_pr_save.add_argument("name", help="Preset name (e.g. ai-agent-watch)")
    p_pr_save.add_argument("--description", default="")
    p_pr_save.add_argument("--hours", type=int, default=None, help="Explicit hours for this preset (omit to inherit global default_hours)")
    p_pr_save.add_argument("--sources", action="append", default=[])
    p_pr_save.add_argument("--tags", action="append", default=[])
    p_pr_save.add_argument("--exclude-sources", action="append", default=[])
    p_pr_save.add_argument("--search", default=None, help="Default dynamic search query")
    p_pr_save.add_argument("--search-engines", action="append", default=[], help="google_news,gdelt,twitter")
    p_pr_save.add_argument("--default-filter", default="{}", help="JSON object for FilterSpec")
    _add_json_flag(p_pr_save)

    p_pr_rm = pr_sub.add_parser("remove", help="Persistently remove a preset")
    p_pr_rm.add_argument("name")
    _add_json_flag(p_pr_rm)

    # ------------------------------------------------------------------
    # Persistent management: global config (e.g. default_hours)
    # ------------------------------------------------------------------
    p_cfg = sub.add_parser("config", help="Persistently view or update global settings in config/sources.json")
    cfg_sub = p_cfg.add_subparsers(dest="config_cmd", required=True)

    p_cfg_show = cfg_sub.add_parser("show", help="Show global config (including default_hours)")
    _add_json_flag(p_cfg_show)

    p_cfg_hours = cfg_sub.add_parser("set-hours", help="Persistently set global default fetch window (hours)")
    p_cfg_hours.add_argument("hours", type=int, help="Default time window in hours (e.g. 24 for daily)")
    _add_json_flag(p_cfg_hours)

    # ------------------------------------------------------------------
    # One-off runtime commands (never modify config/)
    # ------------------------------------------------------------------
    p_fetch = sub.add_parser("fetch", help="One-off dynamic fetch + code-level filter (caches snapshot locally)")
    p_fetch.add_argument("--preset", default=None, help="Use a saved direction preset as base")
    p_fetch.add_argument("--sources", action="append", default=[], help="Explicit source IDs (comma-separated or repeatable)")
    p_fetch.add_argument("--tags", action="append", default=[], help="Select enabled sources matching tags")
    p_fetch.add_argument("--exclude-sources", action="append", default=[], help="Exclude specific source IDs for this run")
    p_fetch.add_argument("--rss-url", action="append", default=[], help="Ad-hoc one-off RSS URL(s) without saving to config")
    p_fetch.add_argument("--search", default=None, help="Dynamic one-off search query (runs Google News / GDELT / X)")
    p_fetch.add_argument("--search-engines", action="append", default=[], help="Engines for --search: google_news,gdelt,twitter (default: google_news)")
    p_fetch.add_argument("--search-lang", default="en", help="Language for Google News search (default: en)")
    p_fetch.add_argument("--search-country", default="US", help="Country for Google News search (default: US)")
    p_fetch.add_argument("--search-max", type=int, default=30, help="Max results per dynamic search engine (default: 30)")
    p_fetch.add_argument("--hours", type=int, default=None, help="Time window in hours (default: preset or 24)")
    _add_filter_flags(p_fetch, include_source_filters=True)
    p_fetch.add_argument("--snippet-chars", type=int, default=200, help="Snippet length in compact mode (default: 200)")
    p_fetch.add_argument("--full", action="store_true", help="Return full item bodies instead of compact manifest")
    p_fetch.add_argument("--extract-fulltext", action="store_true", help="Extract article fulltext during fetch (slower)")
    p_fetch.add_argument("--mark-seen", action="store_true", help="Mark returned items as seen after fetching")
    _add_json_flag(p_fetch)

    p_filter = sub.add_parser("filter", help="Re-filter a cached run snapshot with new criteria (zero network calls)")
    p_filter.add_argument("run_id", help="Run ID or 'latest'")
    _add_filter_flags(p_filter, include_source_filters=True)
    p_filter.add_argument("--snippet-chars", type=int, default=200)
    p_filter.add_argument("--full", action="store_true")
    _add_json_flag(p_filter)

    p_items = sub.add_parser("items", help="Inspect full details/comments for specific item IDs from a cached run")
    p_items.add_argument("run_id", help="Run ID or 'latest'")
    p_items.add_argument("--ids", action="append", required=True, help="Item IDs (comma-separated or repeatable)")
    p_items.add_argument("--extract-fulltext", action="store_true", help="Fetch full article text via trafilatura when content is missing/short")
    p_items.add_argument("--force-extract", action="store_true", help="Re-extract fulltext even if item already has content")
    p_items.add_argument("--no-comments", action="store_true", help="Omit comments from output")
    p_items.add_argument("--max-chars", type=int, default=None, help="Optional max characters per item content")
    _add_json_flag(p_items)

    p_extract = sub.add_parser("extract", help="On-demand clean article text extraction for arbitrary URL(s)")
    p_extract.add_argument("urls", nargs="+", help="One or more webpage URLs")
    p_extract.add_argument("--max-chars", type=int, default=None)
    _add_json_flag(p_extract)

    p_runs = sub.add_parser("runs", help="Inspect cached local fetch runs")
    r_sub = p_runs.add_subparsers(dest="runs_cmd", required=True)
    p_r_list = r_sub.add_parser("list", help="List recent run snapshots")
    p_r_list.add_argument("--limit", type=int, default=20)
    _add_json_flag(p_r_list)

    p_seen = sub.add_parser("seen", help="Manage incremental deduplication state (data/state/seen.json)")
    se_sub = p_seen.add_subparsers(dest="seen_cmd", required=True)
    p_se_mark = se_sub.add_parser("mark", help="Mark all or selected items in a run as seen")
    p_se_mark.add_argument("run_id", help="Run ID or 'latest'")
    p_se_mark.add_argument("--ids", action="append", default=[], help="Optional subset of item IDs")
    _add_json_flag(p_se_mark)
    p_se_stats = se_sub.add_parser("stats", help="Show seen-state statistics")
    _add_json_flag(p_se_stats)
    p_se_clear = se_sub.add_parser("clear", help="Reset seen state")
    _add_json_flag(p_se_clear)

    p_export = sub.add_parser("export", help="Export raw items to a local Markdown or JSON file")
    p_export.add_argument("run_id", help="Run ID or 'latest'")
    p_export.add_argument("--ids", action="append", default=[], help="Optional subset of item IDs")
    _add_filter_flags(p_export, include_source_filters=True)
    p_export.add_argument("--format", dest="fmt", choices=["md", "json", "compact-json"], default="md")
    p_export.add_argument("-o", "--output", default=None, help="Output file path (default: <data-dir>/exports/...)")
    p_export.add_argument("--no-comments", action="store_true", help="Omit comments in Markdown export")
    p_export.add_argument("--mark-seen", action="store_true", help="Mark exported items as seen")
    _add_json_flag(p_export)

    return parser


def _print_human(command: str, data: dict[str, Any]) -> None:
    if command == "sources_list":
        print(
            f"Sources ({data['source_count']}) from {data['config_dir']} "
            f"(default_hours={data.get('default_hours', 24)}h):"
        )
        for s in data["sources"]:
            flag = "ON " if s["enabled"] else "OFF"
            tags = ",".join(s["tags"])
            print(f"  [{flag}] {s['id']:<22} ({s['type']:<11}) {s['name']}  tags=[{tags}]")
    elif command == "presets_list":
        default_h = data.get("default_hours", 24)
        print(f"Presets ({data['preset_count']}) (global default_hours={default_h}h):")
        for name, spec in data["presets"].items():
            h_label = f"{spec['hours']}h" if spec.get("hours") is not None else f"default:{default_h}h"
            print(f"  - {name:<14} ({h_label}) {spec['description']}")
    elif command in {"fetch", "filter"}:
        meta = data["meta"]
        stats = data["filter_stats"]
        print(
            f"Run {data['run_id']} | status={meta['status']} | "
            f"fetched={meta['deduped_count']} | matched={stats['after_filter']} | returned={data['returned_count']}"
        )
        for idx, it in enumerate(data["items"], 1):
            score = f" ★{it['score']}" if it.get("score") is not None else ""
            cmts = f" 💬{it['comment_count']}" if it.get("comment_count") else ""
            seen = " [seen]" if it.get("seen") else ""
            print(f"  {idx:>2}. [{it['source_id']}] {it['title']}{score}{cmts}{seen}")
            print(f"      id={it['id']} | {it['url']}")
            if it.get("snippet"):
                print(f"      {it['snippet']}")
    elif command == "items":
        print(f"Run {data['run_id']} | found {data['found']}/{data['requested']} items")
        for it in data["items"]:
            print(f"\n=== {it['title']} ===")
            print(f"ID: {it['id']} | Source: {it['source_id']} | URL: {it['url']}")
            if it.get("content"):
                print(it["content"])
            if it.get("comments"):
                print(f"\nComments ({len(it['comments'])}):")
                for c in it["comments"]:
                    print(f"  - {c.get('author') or 'anon'}: {c['text']}")
    elif command == "runs_list":
        print(f"Recent runs ({data['count']}):")
        for r in data["runs"]:
            print(
                f"  - {r['run_id']} | {r['fetched_at']} | {r['status']} | "
                f"{r['deduped_count']} items | preset={r.get('preset')} | search={r.get('search_query')}"
            )
    else:
        print(json.dumps(data, ensure_ascii=False, indent=2))


def _has_any_filter(args: argparse.Namespace) -> bool:
    return any(
        [
            _split_csv(getattr(args, "filter_sources", None)),
            _split_csv(getattr(args, "filter_exclude_sources", None)),
            _split_csv(getattr(args, "filter_types", None)),
            _split_csv(getattr(args, "filter_tags", None)),
            _split_csv(getattr(args, "include", None)),
            _split_csv(getattr(args, "exclude", None)),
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
    parser = build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "as_json", False))

    service = RadarService(
        workspace_dir=args.workspace,
        config_dir=args.config_dir,
        data_dir=args.data_dir,
        horizon_path=args.horizon_path,
    )

    try:
        render_key = args.command
        if args.command == "sources":
            if args.sources_cmd == "list":
                result = service.list_catalog(
                    enabled_only=args.enabled_only,
                    tag=args.tag,
                    source_type=args.source_type,
                )
                render_key = "sources_list"
            elif args.sources_cmd == "add":
                params = json.loads(args.params)
                if args.url:
                    params["url"] = args.url
                if args.channel:
                    params["channel"] = args.channel
                if args.query:
                    params["query"] = args.query
                if args.content_extractor:
                    params["content_extractor"] = args.content_extractor
                entry = SourceEntry(
                    id=args.id,
                    name=args.name,
                    type=args.source_type,
                    enabled=not args.disabled,
                    tags=_split_csv(args.tags),
                    params=params,
                )
                result = service.add_source(entry, overwrite=args.overwrite)
            elif args.sources_cmd == "update":
                params = json.loads(args.params) if args.params is not None else None
                tags = _split_csv(args.tags) if args.tags is not None else None
                result = service.update_source(
                    args.id,
                    name=args.name,
                    enabled=args.enabled,
                    tags=tags,
                    add_tags=_split_csv(args.add_tags),
                    remove_tags=_split_csv(args.remove_tags),
                    params=params,
                    merge_params=not args.replace_params,
                )
            elif args.sources_cmd == "enable":
                result = service.update_source(args.id, enabled=True)
            elif args.sources_cmd == "disable":
                result = service.update_source(args.id, enabled=False)
            elif args.sources_cmd == "remove":
                result = service.remove_source(args.id)
            else:
                parser.error(f"Unknown sources subcommand: {args.sources_cmd}")
        elif args.command == "presets":
            if args.presets_cmd == "list":
                result = service.list_catalog()
                render_key = "presets_list"
            elif args.presets_cmd == "save":
                default_filter = FilterSpec.model_validate(json.loads(args.default_filter))
                preset = PresetSpec(
                    description=args.description,
                    hours=args.hours,
                    sources=_split_csv(args.sources),
                    tags=_split_csv(args.tags),
                    exclude_sources=_split_csv(args.exclude_sources),
                    search_query=args.search,
                    search_engines=_split_csv(args.search_engines),
                    default_filter=default_filter,
                )
                result = service.save_preset(args.name, preset)
            elif args.presets_cmd == "remove":
                result = service.remove_preset(args.name)
            else:
                parser.error(f"Unknown presets subcommand: {args.presets_cmd}")
        elif args.command == "config":
            if args.config_cmd == "show":
                result = service.get_config()
            elif args.config_cmd == "set-hours":
                result = service.set_default_hours(args.hours)
            else:
                parser.error(f"Unknown config subcommand: {args.config_cmd}")
        elif args.command == "fetch":
            engines = _split_csv(args.search_engines) or ["google_news"]
            req = FetchRequest(
                preset=args.preset,
                sources=_split_csv(args.sources),
                tags=_split_csv(args.tags),
                exclude_sources=_split_csv(args.exclude_sources),
                adhoc_rss_urls=list(args.rss_url),
                search_query=args.search,
                search_engines=engines,
                search_language=args.search_lang,
                search_country=args.search_country,
                search_max_results=args.search_max,
                hours=args.hours,
                filter=_build_filter_spec(args),
                snippet_chars=args.snippet_chars,
                extract_fulltext=args.extract_fulltext,
                mark_seen=args.mark_seen,
            )
            result = asyncio.run(service.fetch(req, quiet=as_json, compact=not args.full))
        elif args.command == "filter":
            spec = _build_filter_spec(args)
            result = service.filter_run(
                args.run_id,
                spec,
                compact=not args.full,
                snippet_chars=args.snippet_chars,
            )
        elif args.command == "items":
            result = asyncio.run(
                service.get_items(
                    args.run_id,
                    _split_csv(args.ids),
                    extract_fulltext=args.extract_fulltext,
                    force_extract=args.force_extract,
                    include_comments=not args.no_comments,
                    max_content_chars=args.max_chars,
                )
            )
        elif args.command == "extract":
            result = asyncio.run(service.extract_urls(args.urls, max_chars=args.max_chars))
        elif args.command == "runs":
            result = service.list_runs(limit=args.limit)
            render_key = "runs_list"
        elif args.command == "seen":
            if args.seen_cmd == "mark":
                result = service.mark_seen(args.run_id, _split_csv(args.ids) or None)
            elif args.seen_cmd == "stats":
                result = service.seen_stats()
            elif args.seen_cmd == "clear":
                result = service.clear_seen()
            else:
                parser.error(f"Unknown seen subcommand: {args.seen_cmd}")
        elif args.command == "export":
            filter_spec = _build_filter_spec(args) if _has_any_filter(args) else None
            result = service.export_run(
                args.run_id,
                item_ids=_split_csv(args.ids) or None,
                filter_spec=filter_spec,
                fmt=args.fmt,
                output_path=args.output,
                include_comments=not args.no_comments,
                mark_seen=args.mark_seen,
            )
        else:
            parser.error(f"Unknown command: {args.command}")
    except Exception as exc:
        if as_json:
            print(
                json.dumps(
                    {"ok": False, "error": {"type": type(exc).__name__, "message": str(exc)}},
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print(f"Error ({type(exc).__name__}): {exc}", file=sys.stderr)
        sys.exit(1)

    if as_json:
        print(json.dumps({"ok": True, "data": result}, ensure_ascii=False, indent=2))
    else:
        _print_human(render_key, result)


if __name__ == "__main__":
    main()
