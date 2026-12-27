"""Local raw export (Markdown / JSON) for horizon-radar.

Destination delivery (Google Drive, Notion, Obsidian, Slack, etc.) is intentionally left to
the controlling AI assistant so this engine stays 100% local and decoupled.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from .models import NormalizedItem, RunMeta


def render_raw_markdown(
    meta: RunMeta,
    items: list[NormalizedItem],
    *,
    include_comments: bool = True,
) -> str:
    """Render raw items into a clean chronological Markdown document without summarizing."""
    fetched_date = meta.fetched_at.strftime("%Y-%m-%d")
    lines = [
        f"# Horizon Radar Raw Feed · {fetched_date}",
        "",
        f"- Run ID: `{meta.run_id}`",
        f"- Fetched at: `{meta.fetched_at.isoformat()}`",
        f"- Window: last `{meta.window_hours}` hours (since `{meta.since.isoformat()}`)",
        f"- Status: `{meta.status}`",
        f"- Items exported: `{len(items)}` (run deduped total: `{meta.deduped_count}`, raw before URL dedup: `{meta.raw_before_merge}`)",
    ]
    if meta.preset:
        lines.append(f"- Preset: `{meta.preset}`")
    if meta.search_query:
        lines.append(f"- Search query: `{meta.search_query}`")

    lines.extend(["", "## Sources", ""])
    for outcome in meta.outcomes:
        err = f" — `{outcome.error}`" if outcome.error else ""
        lines.append(
            f"- **{outcome.source}**: `{outcome.status}` ({outcome.item_count} items){err}"
        )

    lines.extend(["", "---", ""])

    for idx, item in enumerate(items, 1):
        source_label = f"{item.source_type} / {item.source_name} (`{item.source_id}`)"
        lines.append(f"## {idx}. {item.title.strip() or '(no title)'}")
        lines.append("")
        lines.append(f"- ID: `{item.id}`")
        lines.append(f"- Source: {source_label}")
        if item.tags:
            lines.append(f"- Tags: {', '.join(f'`{t}`' for t in item.tags)}")
        lines.append(f"- Published: `{item.published_at.isoformat()}`")
        lines.append(f"- URL: {item.url}")
        if item.score is not None:
            lines.append(f"- Score: `{item.score}`")
        lines.append("")

        content = (item.content or "").strip()
        if content:
            lines.append(content)
            lines.append("")

        if include_comments and item.comments:
            lines.append(f"### Comments ({len(item.comments)})")
            lines.append("")
            for comment in item.comments:
                author = comment.author or "anonymous"
                text = (comment.text or "").strip().replace("\n", "\n  ")
                if text:
                    lines.append(f"- **{author}**: {text}")
            lines.append("")

        lines.extend(["---", ""])

    return "\n".join(lines).rstrip() + "\n"


def export_items(
    meta: RunMeta,
    items: list[NormalizedItem],
    *,
    data_dir: Path,
    fmt: Literal["md", "json", "compact-json"] = "md",
    output_path: Path | None = None,
    include_comments: bool = True,
) -> dict[str, Any]:
    """Write raw items to a local Markdown or JSON file under data/exports/ (or output_path)."""
    date_str = meta.fetched_at.strftime("%Y-%m-%d")
    ext = "md" if fmt == "md" else "json"
    default_name = f"horizon-raw-{date_str}-{meta.run_id[-6:]}.{ext}"
    target = output_path or (data_dir / "exports" / default_name)
    target.parent.mkdir(parents=True, exist_ok=True)

    if fmt == "md":
        rendered = render_raw_markdown(meta, items, include_comments=include_comments)
        target.write_text(rendered, encoding="utf-8")
    elif fmt == "compact-json":
        payload = {
            "meta": meta.model_dump(mode="json"),
            "item_count": len(items),
            "items": [it.to_compact().model_dump(mode="json") for it in items],
        }
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    else:
        payload = {
            "meta": meta.model_dump(mode="json"),
            "item_count": len(items),
            "items": [it.model_dump(mode="json") for it in items],
        }
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return {
        "run_id": meta.run_id,
        "format": fmt,
        "item_count": len(items),
        "output_path": str(target),
        "bytes": target.stat().st_size,
    }
