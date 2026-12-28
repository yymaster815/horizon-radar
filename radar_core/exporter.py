"""纯本地原文导出模块（支持 Markdown / JSON / Compact JSON）。

本模块只负责把结构化原文落盘到本地，不绑定任何外部云盘或推送渠道；
导出后的进一步总结、分发（Notion / Obsidian / Drive / 飞书等）由上层 AI 助理决定。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from .models import NormalizedItem, RunMeta


def render_raw_markdown(
    run_meta: RunMeta,
    items: list[NormalizedItem],
    *,
    include_comments: bool = True,
) -> str:
    """将抓取条目按时间顺序列为干净的纯原文 Markdown 文档（不做 AI 改写或摘要）。"""
    fetched_date = run_meta.fetched_at.strftime("%Y-%m-%d")
    markdown_lines = [
        f"# Horizon Radar Raw Feed · {fetched_date}",
        "",
        f"- Run ID: `{run_meta.run_id}`",
        f"- Fetched at: `{run_meta.fetched_at.isoformat()}`",
        f"- Window: last `{run_meta.window_hours}` hours (since `{run_meta.since.isoformat()}`)",
        f"- Status: `{run_meta.status}`",
        (
            f"- Items exported: `{len(items)}` "
            f"(run deduped total: `{run_meta.deduped_count}`, "
            f"raw before URL dedup: `{run_meta.raw_before_merge}`)"
        ),
    ]
    if run_meta.preset:
        markdown_lines.append(f"- Preset: `{run_meta.preset}`")
    if run_meta.search_query:
        markdown_lines.append(f"- Search query: `{run_meta.search_query}`")

    # 汇总各数据源渠道的执行状态
    markdown_lines.extend(["", "## Sources", ""])
    for outcome in run_meta.outcomes:
        error_suffix = f" — `{outcome.error}`" if outcome.error else ""
        markdown_lines.append(
            f"- **{outcome.source}**: `{outcome.status}` ({outcome.item_count} items){error_suffix}"
        )

    markdown_lines.extend(["", "---", ""])

    # 逐条渲染标题、元信息、正文和社区评论
    for item_index, item in enumerate(items, 1):
        source_label = f"{item.source_type} / {item.source_name} (`{item.source_id}`)"
        markdown_lines.append(f"## {item_index}. {item.title.strip() or '(no title)'}")
        markdown_lines.append("")
        markdown_lines.append(f"- ID: `{item.id}`")
        markdown_lines.append(f"- Source: {source_label}")
        if item.tags:
            formatted_tags = ", ".join(f"`{tag}`" for tag in item.tags)
            markdown_lines.append(f"- Tags: {formatted_tags}")
        markdown_lines.append(f"- Published: `{item.published_at.isoformat()}`")
        markdown_lines.append(f"- URL: {item.url}")
        if item.score is not None:
            markdown_lines.append(f"- Score: `{item.score}`")
        markdown_lines.append("")

        body_text = (item.content or "").strip()
        if body_text:
            markdown_lines.append(body_text)
            markdown_lines.append("")

        if include_comments and item.comments:
            markdown_lines.append(f"### Comments ({len(item.comments)})")
            markdown_lines.append("")
            for comment in item.comments:
                comment_author = comment.author or "anonymous"
                comment_text = (comment.text or "").strip().replace("\n", "\n  ")
                if comment_text:
                    markdown_lines.append(f"- **{comment_author}**: {comment_text}")
            markdown_lines.append("")

        markdown_lines.extend(["---", ""])

    return "\n".join(markdown_lines).rstrip() + "\n"


def export_items(
    meta: RunMeta,
    items: list[NormalizedItem],
    *,
    data_dir: Path,
    fmt: Literal["md", "json", "compact-json"] = "md",
    output_path: Path | None = None,
    include_comments: bool = True,
) -> dict[str, Any]:
    """将条目导出到本地 Markdown 或 JSON 文件（默认输出到 data/exports/）。"""
    export_date = meta.fetched_at.strftime("%Y-%m-%d")
    file_extension = "md" if fmt == "md" else "json"
    default_filename = f"horizon-raw-{export_date}-{meta.run_id[-6:]}.{file_extension}"
    target_path = output_path or (data_dir / "exports" / default_filename)
    target_path.parent.mkdir(parents=True, exist_ok=True)

    if fmt == "md":
        markdown_document = render_raw_markdown(meta, items, include_comments=include_comments)
        target_path.write_text(markdown_document, encoding="utf-8")
    elif fmt == "compact-json":
        compact_payload = {
            "meta": meta.model_dump(mode="json"),
            "item_count": len(items),
            "items": [item.to_compact().model_dump(mode="json") for item in items],
        }
        target_path.write_text(
            json.dumps(compact_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    else:
        full_payload = {
            "meta": meta.model_dump(mode="json"),
            "item_count": len(items),
            "items": [item.model_dump(mode="json") for item in items],
        }
        target_path.write_text(
            json.dumps(full_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    return {
        "run_id": meta.run_id,
        "format": fmt,
        "item_count": len(items),
        "output_path": str(target_path),
        "bytes": target_path.stat().st_size,
    }
