"""Deterministic code-level filtering, sorting, and pagination for fetched items."""

from __future__ import annotations

import re
from datetime import timezone
from typing import Any

from .models import FilterSpec, NormalizedItem, strip_html


def _to_utc(dt):
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _searchable_text(item: NormalizedItem, include_comments: bool) -> str:
    parts = [
        item.title or "",
        strip_html(item.content),
        item.author or "",
        item.source_name or "",
        " ".join(item.tags),
    ]
    if include_comments and item.comments:
        parts.extend(c.text for c in item.comments if c.text)
    return "\n".join(parts)


def apply_filter(
    items: list[NormalizedItem],
    spec: FilterSpec,
    *,
    seen_ids: set[str] | None = None,
    seen_urls: set[str] | None = None,
) -> tuple[list[NormalizedItem], dict[str, Any]]:
    """Filter, sort, and slice items deterministically without calling any AI."""
    seen_ids = seen_ids or set()
    seen_urls = seen_urls or set()

    compiled_regex = re.compile(spec.regex, re.IGNORECASE) if spec.regex else None

    include_sources = {s.strip().lower() for s in spec.sources if s.strip()}
    exclude_sources = {s.strip().lower() for s in spec.exclude_sources if s.strip()}
    source_types = {t.strip().lower() for t in spec.source_types if t.strip()}
    filter_tags = {t.strip().lower() for t in spec.tags if t.strip()}
    include_kw = [k.strip().lower() for k in spec.include_keywords if k.strip()]
    exclude_kw = [k.strip().lower() for k in spec.exclude_keywords if k.strip()]

    after_dt = _to_utc(spec.published_after) if spec.published_after else None
    before_dt = _to_utc(spec.published_before) if spec.published_before else None

    stats = {
        "total_input": len(items),
        "dropped_by_source": 0,
        "dropped_by_tag": 0,
        "dropped_by_keyword": 0,
        "dropped_by_exclude": 0,
        "dropped_by_regex": 0,
        "dropped_by_score": 0,
        "dropped_by_comments": 0,
        "dropped_by_time": 0,
        "dropped_by_seen": 0,
    }

    matched: list[NormalizedItem] = []

    for item in items:
        sid = item.source_id.lower()
        sname = item.source_name.lower()

        if include_sources and sid not in include_sources and sname not in include_sources:
            stats["dropped_by_source"] += 1
            continue
        if exclude_sources and (sid in exclude_sources or sname in exclude_sources):
            stats["dropped_by_source"] += 1
            continue
        if source_types and item.source_type.lower() not in source_types:
            stats["dropped_by_source"] += 1
            continue

        if filter_tags:
            item_tags = {t.lower() for t in item.tags}
            if spec.tags_match == "all":
                if not filter_tags.issubset(item_tags):
                    stats["dropped_by_tag"] += 1
                    continue
            else:
                if not filter_tags.intersection(item_tags):
                    stats["dropped_by_tag"] += 1
                    continue

        if spec.min_score is not None:
            if item.score is None or item.score < spec.min_score:
                stats["dropped_by_score"] += 1
                continue

        if spec.has_comments is not None:
            has_c = item.comment_count > 0
            if has_c != spec.has_comments:
                stats["dropped_by_comments"] += 1
                continue

        pub_utc = _to_utc(item.published_at)
        if after_dt and pub_utc < after_dt:
            stats["dropped_by_time"] += 1
            continue
        if before_dt and pub_utc > before_dt:
            stats["dropped_by_time"] += 1
            continue

        if spec.only_unseen and (item.id in seen_ids or item.url in seen_urls):
            stats["dropped_by_seen"] += 1
            continue

        if include_kw or exclude_kw or compiled_regex:
            haystack = _searchable_text(item, spec.search_in_comments)
            haystack_lower = haystack.lower()

            if include_kw:
                ok = (
                    all(kw in haystack_lower for kw in include_kw)
                    if spec.keyword_match == "all"
                    else any(kw in haystack_lower for kw in include_kw)
                )
                if not ok:
                    stats["dropped_by_keyword"] += 1
                    continue

            if exclude_kw and any(kw in haystack_lower for kw in exclude_kw):
                stats["dropped_by_exclude"] += 1
                continue

            if compiled_regex and not compiled_regex.search(haystack):
                stats["dropped_by_regex"] += 1
                continue

        matched.append(item)

    # Deterministic sorting
    if spec.sort_by == "score":
        matched.sort(
            key=lambda it: (
                it.score is not None,
                it.score if it.score is not None else -1,
                _to_utc(it.published_at),
            ),
            reverse=spec.sort_desc,
        )
    elif spec.sort_by == "comments":
        matched.sort(
            key=lambda it: (it.comment_count, _to_utc(it.published_at)),
            reverse=spec.sort_desc,
        )
    elif spec.sort_by == "source":
        matched.sort(
            key=lambda it: (it.source_id, _to_utc(it.published_at)),
            reverse=spec.sort_desc,
        )
    else:
        matched.sort(key=lambda it: _to_utc(it.published_at), reverse=spec.sort_desc)

    stats["after_filter"] = len(matched)

    # Pagination
    sliced = matched[spec.offset :]
    if spec.limit is not None:
        sliced = sliced[: spec.limit]

    stats["returned"] = len(sliced)
    return sliced, stats
