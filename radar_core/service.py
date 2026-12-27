"""Unified RadarService facade shared by both CLI (`radar`) and MCP (`radar-mcp`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from .catalog import SourceCatalog
from .exporter import export_items
from .extractor import enrich_items_with_fulltext, extract_urls
from .fetcher import fetch_from_horizon
from .filters import apply_filter
from .models import (
    FetchRequest,
    FilterSpec,
    NormalizedItem,
    PresetSpec,
    SourceEntry,
)
from .store import RunStore, SeenStore


class RadarService:
    """Single source of truth for all horizon-radar operations (zero LLM calls)."""

    def __init__(
        self,
        *,
        workspace_dir: Path | str = ".",
        config_dir: Path | str | None = None,
        data_dir: Path | str | None = None,
        horizon_path: str | None = None,
    ) -> None:
        self.workspace_dir = Path(workspace_dir).expanduser().resolve()
        self.config_dir = (
            Path(config_dir).expanduser() if config_dir else self.workspace_dir / "config"
        )
        self.data_dir = Path(data_dir).expanduser() if data_dir else self.workspace_dir / "data"
        self.horizon_path = horizon_path

        self.catalog = SourceCatalog(self.config_dir)
        self.runs = RunStore(self.data_dir)
        self.seen = SeenStore(self.data_dir)

    # ------------------------------------------------------------------
    # Catalog: read & persistent mutations
    # ------------------------------------------------------------------

    def list_catalog(
        self,
        *,
        enabled_only: bool = False,
        tag: str | None = None,
        source_type: str | None = None,
    ) -> dict[str, Any]:
        sources = self.catalog.list_sources(
            enabled_only=enabled_only,
            tag=tag,
            source_type=source_type,
        )
        presets = self.catalog.list_presets()
        return {
            "config_dir": str(self.config_dir),
            "default_hours": self.catalog.get_default_hours(),
            "source_count": len(sources),
            "sources": [s.model_dump(mode="json") for s in sources],
            "preset_count": len(presets),
            "presets": {k: v.model_dump(mode="json") for k, v in presets.items()},
        }

    def get_config(self) -> dict[str, Any]:
        return {
            "config_dir": str(self.config_dir),
            "sources_path": str(self.catalog.sources_path),
            "presets_path": str(self.catalog.presets_path),
            "default_hours": self.catalog.get_default_hours(),
        }

    def set_default_hours(self, hours: int) -> dict[str, Any]:
        saved = self.catalog.set_default_hours(hours)
        return {
            "action": "set_default_hours",
            "default_hours": saved,
            "sources_path": str(self.catalog.sources_path),
        }

    def add_source(self, entry: SourceEntry, *, overwrite: bool = False) -> dict[str, Any]:
        saved = self.catalog.add_source(entry, overwrite=overwrite)
        return {"action": "add_source", "source": saved.model_dump(mode="json")}

    def update_source(
        self,
        source_id: str,
        *,
        name: str | None = None,
        enabled: bool | None = None,
        tags: list[str] | None = None,
        add_tags: list[str] | None = None,
        remove_tags: list[str] | None = None,
        params: dict[str, Any] | None = None,
        merge_params: bool = True,
    ) -> dict[str, Any]:
        updated = self.catalog.update_source(
            source_id,
            name=name,
            enabled=enabled,
            tags=tags,
            add_tags=add_tags,
            remove_tags=remove_tags,
            params=params,
            merge_params=merge_params,
        )
        return {"action": "update_source", "source": updated.model_dump(mode="json")}

    def remove_source(self, source_id: str) -> dict[str, Any]:
        removed = self.catalog.remove_source(source_id)
        return {"action": "remove_source", "removed": removed.model_dump(mode="json")}

    def save_preset(self, name: str, preset: PresetSpec) -> dict[str, Any]:
        key, saved = self.catalog.save_preset(name, preset)
        return {"action": "save_preset", "name": key, "preset": saved.model_dump(mode="json")}

    def remove_preset(self, name: str) -> dict[str, Any]:
        removed = self.catalog.remove_preset(name)
        return {"action": "remove_preset", "name": name, "removed": removed.model_dump(mode="json")}

    # ------------------------------------------------------------------
    # One-off dynamic fetch + deterministic filter
    # ------------------------------------------------------------------

    async def fetch(
        self,
        request: FetchRequest,
        *,
        quiet: bool = False,
        compact: bool = True,
    ) -> dict[str, Any]:
        (
            selected_sources,
            hours,
            effective_filter,
            search_query,
            search_engines,
        ) = self.catalog.resolve_fetch_plan(request)

        meta, all_items = await fetch_from_horizon(
            sources=selected_sources,
            hours=hours,
            preset=request.preset,
            adhoc_rss_urls=request.adhoc_rss_urls,
            search_query=search_query,
            search_engines=search_engines,
            search_language=request.search_language,
            search_country=request.search_country,
            search_max_results=request.search_max_results,
            horizon_path=self.horizon_path,
            quiet=quiet,
        )

        if request.extract_fulltext and all_items:
            all_items, _ = await enrich_items_with_fulltext(
                all_items,
                horizon_path=self.horizon_path,
            )

        self.runs.save_run(meta, all_items)

        seen_ids, seen_urls = self.seen.get_seen_keys()
        filtered, filter_stats = apply_filter(
            all_items,
            effective_filter,
            seen_ids=seen_ids,
            seen_urls=seen_urls,
        )

        if request.mark_seen and filtered:
            self.seen.mark_seen(filtered)
            seen_ids, seen_urls = self.seen.get_seen_keys()

        return self._format_query_response(
            meta=meta,
            items=filtered,
            filter_stats=filter_stats,
            seen_ids=seen_ids,
            seen_urls=seen_urls,
            compact=compact,
            snippet_chars=request.snippet_chars,
        )

    def filter_run(
        self,
        run_id: str,
        spec: FilterSpec,
        *,
        compact: bool = True,
        snippet_chars: int = 200,
    ) -> dict[str, Any]:
        meta, all_items = self.runs.load_run(run_id)
        seen_ids, seen_urls = self.seen.get_seen_keys()
        filtered, filter_stats = apply_filter(
            all_items,
            spec,
            seen_ids=seen_ids,
            seen_urls=seen_urls,
        )
        return self._format_query_response(
            meta=meta,
            items=filtered,
            filter_stats=filter_stats,
            seen_ids=seen_ids,
            seen_urls=seen_urls,
            compact=compact,
            snippet_chars=snippet_chars,
        )

    async def get_items(
        self,
        run_id: str,
        item_ids: list[str],
        *,
        extract_fulltext: bool = False,
        force_extract: bool = False,
        include_comments: bool = True,
        max_content_chars: int | None = None,
    ) -> dict[str, Any]:
        meta, all_items = self.runs.load_run(run_id)
        by_id = {item.id: item for item in all_items}

        found: list[NormalizedItem] = []
        missing: list[str] = []
        for iid in item_ids:
            cleaned = iid.strip()
            if not cleaned:
                continue
            item = by_id.get(cleaned)
            if item is None:
                missing.append(cleaned)
            else:
                found.append(item)

        extraction_stats = None
        if extract_fulltext and found:
            _, extraction_stats = await enrich_items_with_fulltext(
                found,
                force=force_extract,
                horizon_path=self.horizon_path,
            )
            # Cache newly extracted fulltext back into the run snapshot
            if extraction_stats["succeeded"] > 0:
                self.runs.save_items(meta.run_id, all_items)

        serialized: list[dict[str, Any]] = []
        for item in found:
            row = item.model_dump(mode="json")
            if not include_comments:
                row["comments"] = []
            if max_content_chars is not None and row.get("content") and len(row["content"]) > max_content_chars:
                row["content"] = row["content"][:max_content_chars].rstrip() + "…"
                row["content_truncated"] = True
            serialized.append(row)

        return {
            "run_id": meta.run_id,
            "requested": len(item_ids),
            "found": len(serialized),
            "missing_ids": missing,
            "extraction": extraction_stats,
            "items": serialized,
        }

    async def extract_urls(
        self,
        urls: list[str],
        *,
        max_chars: int | None = None,
    ) -> dict[str, Any]:
        results = await extract_urls(
            urls,
            max_chars=max_chars,
            horizon_path=self.horizon_path,
        )
        return {
            "count": len(results),
            "succeeded": sum(1 for r in results if r["ok"]),
            "results": results,
        }

    # ------------------------------------------------------------------
    # Runs, seen state, and export
    # ------------------------------------------------------------------

    def list_runs(self, limit: int = 20) -> dict[str, Any]:
        metas = self.runs.list_runs(limit=limit)
        return {
            "count": len(metas),
            "runs": [m.model_dump(mode="json") for m in metas],
        }

    def mark_seen(self, run_id: str, item_ids: list[str] | None = None) -> dict[str, Any]:
        meta, all_items = self.runs.load_run(run_id)
        if item_ids:
            wanted = {i.strip() for i in item_ids if i.strip()}
            targets = [item for item in all_items if item.id in wanted]
        else:
            targets = all_items
        added = self.seen.mark_seen(targets)
        return {
            "run_id": meta.run_id,
            "marked": len(targets),
            "newly_added": added,
            **self.seen.stats(),
        }

    def seen_stats(self) -> dict[str, Any]:
        return self.seen.stats()

    def clear_seen(self) -> dict[str, Any]:
        cleared = self.seen.clear()
        return {"cleared": cleared, **self.seen.stats()}

    def export_run(
        self,
        run_id: str,
        *,
        item_ids: list[str] | None = None,
        filter_spec: FilterSpec | None = None,
        fmt: Literal["md", "json", "compact-json"] = "md",
        output_path: Path | str | None = None,
        include_comments: bool = True,
        mark_seen: bool = False,
    ) -> dict[str, Any]:
        meta, all_items = self.runs.load_run(run_id)
        selected = all_items

        if filter_spec is not None:
            seen_ids, seen_urls = self.seen.get_seen_keys()
            selected, _ = apply_filter(
                selected,
                filter_spec,
                seen_ids=seen_ids,
                seen_urls=seen_urls,
            )

        if item_ids:
            wanted = {i.strip() for i in item_ids if i.strip()}
            selected = [item for item in selected if item.id in wanted]

        result = export_items(
            meta,
            selected,
            data_dir=self.data_dir,
            fmt=fmt,
            output_path=Path(output_path).expanduser() if output_path else None,
            include_comments=include_comments,
        )

        if mark_seen and selected:
            result["seen_added"] = self.seen.mark_seen(selected)

        return result

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _format_query_response(
        *,
        meta,
        items: list[NormalizedItem],
        filter_stats: dict[str, Any],
        seen_ids: set[str],
        seen_urls: set[str],
        compact: bool,
        snippet_chars: int,
    ) -> dict[str, Any]:
        if compact:
            rendered_items = [
                it.to_compact(
                    snippet_chars=snippet_chars,
                    seen=(it.id in seen_ids or it.url in seen_urls),
                ).model_dump(mode="json")
                for it in items
            ]
        else:
            rendered_items = [it.model_dump(mode="json") for it in items]

        return {
            "run_id": meta.run_id,
            "meta": meta.model_dump(mode="json"),
            "filter_stats": filter_stats,
            "mode": "compact" if compact else "full",
            "returned_count": len(rendered_items),
            "items": rendered_items,
        }
