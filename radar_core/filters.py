"""确定性代码级过滤、排序与分页引擎（零大模型调用，可对本地快照反复重筛）。"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from .models import FilterSpec, NormalizedItem, strip_html


def convert_to_utc(timestamp: datetime) -> datetime:
    """将任意 datetime 统一转换为 UTC 时区，避免带时区与无时区时间比较报错。"""
    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=timezone.utc)
    return timestamp.astimezone(timezone.utc)


def build_searchable_text(item: NormalizedItem, include_comments: bool) -> str:
    """拼接条目的可检索纯文本（标题、去 HTML 正文、主链接、作者、来源、标签及可选评论）。"""
    text_segments = [
        item.title or "",
        strip_html(item.content),
        item.url or "",
        item.author or "",
        item.source_name or "",
        " ".join(item.tags),
    ]
    if include_comments and item.comments:
        text_segments.extend(comment.text for comment in item.comments if comment.text)
    return "\n".join(text_segments)


def apply_filter(
    items: list[NormalizedItem],
    spec: FilterSpec,
    *,
    seen_ids: set[str] | None = None,
    seen_urls: set[str] | None = None,
) -> tuple[list[NormalizedItem], dict[str, Any]]:
    """按 FilterSpec 对条目执行确定性过滤、排序与分页，并返回各阶段淘汰统计。"""
    known_seen_ids = seen_ids or set()
    known_seen_urls = seen_urls or set()

    # 预先归一化所有匹配条件，避免在循环内重复做大小写转换与正则编译
    compiled_regex = re.compile(spec.regex, re.IGNORECASE) if spec.regex else None
    allowed_sources = {source.strip().lower() for source in spec.sources if source.strip()}
    blocked_sources = {source.strip().lower() for source in spec.exclude_sources if source.strip()}
    allowed_source_types = {
        source_type.strip().lower() for source_type in spec.source_types if source_type.strip()
    }
    required_tags = {tag.strip().lower() for tag in spec.tags if tag.strip()}
    required_keywords = [
        keyword.strip().lower() for keyword in spec.include_keywords if keyword.strip()
    ]
    excluded_keywords = [
        keyword.strip().lower() for keyword in spec.exclude_keywords if keyword.strip()
    ]

    published_after_utc = convert_to_utc(spec.published_after) if spec.published_after else None
    published_before_utc = convert_to_utc(spec.published_before) if spec.published_before else None

    filter_stats: dict[str, Any] = {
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

    matched_items: list[NormalizedItem] = []

    for item in items:
        normalized_source_id = item.source_id.lower()
        normalized_source_name = item.source_name.lower()

        # 1. 按信息源 ID / 名称 / 渠道类型筛选
        if (
            allowed_sources
            and normalized_source_id not in allowed_sources
            and normalized_source_name not in allowed_sources
        ):
            filter_stats["dropped_by_source"] += 1
            continue
        if blocked_sources and (
            normalized_source_id in blocked_sources or normalized_source_name in blocked_sources
        ):
            filter_stats["dropped_by_source"] += 1
            continue
        if allowed_source_types and item.source_type.lower() not in allowed_source_types:
            filter_stats["dropped_by_source"] += 1
            continue

        # 2. 按标签筛选（支持命中任意一个或必须全部命中）
        if required_tags:
            item_tags = {tag.lower() for tag in item.tags}
            tags_matched = (
                required_tags.issubset(item_tags)
                if spec.tags_match == "all"
                else bool(required_tags.intersection(item_tags))
            )
            if not tags_matched:
                filter_stats["dropped_by_tag"] += 1
                continue

        # 3. 按社区热度分与评论存在性筛选
        if spec.min_score is not None:
            if item.score is None or item.score < spec.min_score:
                filter_stats["dropped_by_score"] += 1
                continue

        if spec.has_comments is not None:
            item_has_comments = item.comment_count > 0
            if item_has_comments != spec.has_comments:
                filter_stats["dropped_by_comments"] += 1
                continue

        # 4. 按发布时间区间筛选
        published_at_utc = convert_to_utc(item.published_at)
        if published_after_utc and published_at_utc < published_after_utc:
            filter_stats["dropped_by_time"] += 1
            continue
        if published_before_utc and published_at_utc > published_before_utc:
            filter_stats["dropped_by_time"] += 1
            continue

        # 5. 增量去重：跳过已标记为已读的条目（同时按 ID 和 URL 判重）
        if spec.only_unseen and (item.id in known_seen_ids or item.url in known_seen_urls):
            filter_stats["dropped_by_seen"] += 1
            continue

        # 6. 按关键词与正则表达式筛选（仅在配置了文本条件时才构建纯文本以节省开销）
        if required_keywords or excluded_keywords or compiled_regex:
            searchable_text = build_searchable_text(item, spec.search_in_comments)
            searchable_text_lower = searchable_text.lower()

            if required_keywords:
                keywords_matched = (
                    all(keyword in searchable_text_lower for keyword in required_keywords)
                    if spec.keyword_match == "all"
                    else any(keyword in searchable_text_lower for keyword in required_keywords)
                )
                if not keywords_matched:
                    filter_stats["dropped_by_keyword"] += 1
                    continue

            if excluded_keywords and any(
                keyword in searchable_text_lower for keyword in excluded_keywords
            ):
                filter_stats["dropped_by_exclude"] += 1
                continue

            if compiled_regex and not compiled_regex.search(searchable_text):
                filter_stats["dropped_by_regex"] += 1
                continue

        matched_items.append(item)

    # 7. 确定性排序（所有排序键均以发布时间作为次级兜底，确保结果顺序稳定）
    if spec.sort_by == "score":
        matched_items.sort(
            key=lambda item: (
                item.score is not None,
                item.score if item.score is not None else -1,
                convert_to_utc(item.published_at),
            ),
            reverse=spec.sort_desc,
        )
    elif spec.sort_by == "comments":
        matched_items.sort(
            key=lambda item: (item.comment_count, convert_to_utc(item.published_at)),
            reverse=spec.sort_desc,
        )
    elif spec.sort_by == "source":
        matched_items.sort(
            key=lambda item: (item.source_id, convert_to_utc(item.published_at)),
            reverse=spec.sort_desc,
        )
    else:
        matched_items.sort(key=lambda item: convert_to_utc(item.published_at), reverse=spec.sort_desc)

    filter_stats["after_filter"] = len(matched_items)

    # 8. 分页截断
    paginated_items = matched_items[spec.offset :]
    if spec.limit is not None:
        paginated_items = paginated_items[: spec.limit]

    filter_stats["returned"] = len(paginated_items)
    return paginated_items, filter_stats
