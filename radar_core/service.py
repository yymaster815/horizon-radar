"""统一业务门面层（RadarService），由 CLI（radar）与 MCP Server（radar-mcp）共同复用。

保持单一业务逻辑入口，避免 CLI 与 MCP 出现重复代码或行为分叉。
"""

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
    RunMeta,
    SourceEntry,
)
from .store import RunStore, SeenStore


class RadarService:
    """Horizon Radar 的核心服务门面，串联目录配置、抓取、过滤、缓存与本地导出（零 LLM 调用）。"""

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
    # 目录与配置管理：查询与持久化变更
    # ------------------------------------------------------------------

    def list_catalog(
        self,
        *,
        enabled_only: bool = False,
        tag: str | None = None,
        source_type: str | None = None,
    ) -> dict[str, Any]:
        """列出当前已注册的信息源、专题预设与全局默认抓取时间窗。"""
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
            "sources": [source.model_dump(mode="json") for source in sources],
            "preset_count": len(presets),
            "presets": {
                preset_name: preset_spec.model_dump(mode="json")
                for preset_name, preset_spec in presets.items()
            },
        }

    def get_config(self) -> dict[str, Any]:
        """查看当前生效的配置目录路径与全局默认抓取小时数。"""
        return {
            "config_dir": str(self.config_dir),
            "sources_path": str(self.catalog.sources_path),
            "presets_path": str(self.catalog.presets_path),
            "default_hours": self.catalog.get_default_hours(),
        }

    def set_default_hours(self, hours: int) -> dict[str, Any]:
        """永久修改全局默认抓取时间窗口（default_hours）。"""
        saved_hours = self.catalog.set_default_hours(hours)
        return {
            "action": "set_default_hours",
            "default_hours": saved_hours,
            "sources_path": str(self.catalog.sources_path),
        }

    def add_source(self, entry: SourceEntry, *, overwrite: bool = False) -> dict[str, Any]:
        """永久新增一个信息源到 config/sources.json。"""
        saved_source = self.catalog.add_source(entry, overwrite=overwrite)
        return {"action": "add_source", "source": saved_source.model_dump(mode="json")}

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
        """永久修改已有信息源的名称、启停状态、标签或抓取参数。"""
        updated_source = self.catalog.update_source(
            source_id,
            name=name,
            enabled=enabled,
            tags=tags,
            add_tags=add_tags,
            remove_tags=remove_tags,
            params=params,
            merge_params=merge_params,
        )
        return {"action": "update_source", "source": updated_source.model_dump(mode="json")}

    def remove_source(self, source_id: str) -> dict[str, Any]:
        """从 config/sources.json 永久删除指定信息源。"""
        removed_source = self.catalog.remove_source(source_id)
        return {"action": "remove_source", "removed": removed_source.model_dump(mode="json")}

    def save_preset(self, name: str, preset: PresetSpec) -> dict[str, Any]:
        """永久新增或覆盖一个专题预设到 config/presets.json。"""
        preset_name, saved_preset = self.catalog.save_preset(name, preset)
        return {
            "action": "save_preset",
            "name": preset_name,
            "preset": saved_preset.model_dump(mode="json"),
        }

    def remove_preset(self, name: str) -> dict[str, Any]:
        """从 config/presets.json 永久删除指定专题预设。"""
        removed_preset = self.catalog.remove_preset(name)
        return {
            "action": "remove_preset",
            "name": name,
            "removed": removed_preset.model_dump(mode="json"),
        }

    # ------------------------------------------------------------------
    # 单次运行时操作：抓取、本地重筛、按需全文提取（绝不修改 config/）
    # ------------------------------------------------------------------

    async def fetch(
        self,
        request: FetchRequest,
        *,
        quiet: bool = False,
        compact: bool = True,
    ) -> dict[str, Any]:
        """执行一次动态多源抓取，先完整落盘缓存快照，再按条件过滤并返回紧凑目录或完整条目。"""
        (
            selected_sources,
            effective_hours,
            effective_filter,
            search_query,
            search_engines,
        ) = self.catalog.resolve_fetch_plan(request)

        run_meta, all_items = await fetch_from_horizon(
            sources=selected_sources,
            hours=effective_hours,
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

        # 仅当调用方显式要求抓取阶段抽全文时才执行，默认走按需提取以保持快速响应
        if request.extract_fulltext and all_items:
            all_items, _ = await enrich_items_with_fulltext(
                all_items,
                horizon_path=self.horizon_path,
            )

        # 先将全量抓回结果保存为本地快照，便于后续零网络换条件重筛
        self.runs.save_run(run_meta, all_items)

        seen_ids, seen_urls = self.seen.get_seen_keys()
        filtered_items, filter_stats = apply_filter(
            all_items,
            effective_filter,
            seen_ids=seen_ids,
            seen_urls=seen_urls,
        )

        if request.mark_seen and filtered_items:
            self.seen.mark_seen(filtered_items)
            seen_ids, seen_urls = self.seen.get_seen_keys()

        return self._format_query_response(
            run_meta=run_meta,
            items=filtered_items,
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
        """对本地已缓存的某次抓取快照换条件重新过滤（纯本地运算，零网络请求）。"""
        run_meta, all_items = self.runs.load_run(run_id)
        seen_ids, seen_urls = self.seen.get_seen_keys()
        filtered_items, filter_stats = apply_filter(
            all_items,
            spec,
            seen_ids=seen_ids,
            seen_urls=seen_urls,
        )
        return self._format_query_response(
            run_meta=run_meta,
            items=filtered_items,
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
        """仅针对 AI 选出的少数条目 ID 拉取完整正文与评论，可选触发网页全文提取并回写缓存。"""
        run_meta, all_items = self.runs.load_run(run_id)
        items_by_id = {item.id: item for item in all_items}

        found_items: list[NormalizedItem] = []
        missing_item_ids: list[str] = []
        for raw_item_id in item_ids:
            cleaned_id = raw_item_id.strip()
            if not cleaned_id:
                continue
            matched_item = items_by_id.get(cleaned_id)
            if matched_item is None:
                missing_item_ids.append(cleaned_id)
            else:
                found_items.append(matched_item)

        extraction_stats = None
        if extract_fulltext and found_items:
            _, extraction_stats = await enrich_items_with_fulltext(
                found_items,
                force=force_extract,
                horizon_path=self.horizon_path,
            )
            # 新抽取到的正文直接回写到本地快照，下次再读同一条时直接命中本地缓存
            if extraction_stats["succeeded"] > 0:
                self.runs.save_items(run_meta.run_id, all_items)

        serialized_items: list[dict[str, Any]] = []
        for item in found_items:
            item_payload = item.model_dump(mode="json")
            if not include_comments:
                item_payload["comments"] = []
            if (
                max_content_chars is not None
                and item_payload.get("content")
                and len(item_payload["content"]) > max_content_chars
            ):
                item_payload["content"] = item_payload["content"][:max_content_chars].rstrip() + "…"
                item_payload["content_truncated"] = True
            serialized_items.append(item_payload)

        return {
            "run_id": run_meta.run_id,
            "requested": len(item_ids),
            "found": len(serialized_items),
            "missing_ids": missing_item_ids,
            "extraction": extraction_stats,
            "items": serialized_items,
        }

    async def extract_urls(
        self,
        urls: list[str],
        *,
        max_chars: int | None = None,
    ) -> dict[str, Any]:
        """直接对任意外部网页 URL 列表执行本地正文抽取。"""
        extraction_results = await extract_urls(
            urls,
            max_chars=max_chars,
            horizon_path=self.horizon_path,
        )
        return {
            "count": len(extraction_results),
            "succeeded": sum(1 for result in extraction_results if result["ok"]),
            "results": extraction_results,
        }

    # ------------------------------------------------------------------
    # 快照历史、已读状态与本地导出
    # ------------------------------------------------------------------

    def list_runs(self, limit: int = 20) -> dict[str, Any]:
        """列出最近保存在本地的抓取快照历史。"""
        recent_run_metas = self.runs.list_runs(limit=limit)
        return {
            "count": len(recent_run_metas),
            "runs": [run_meta.model_dump(mode="json") for run_meta in recent_run_metas],
        }

    def mark_seen(self, run_id: str, item_ids: list[str] | None = None) -> dict[str, Any]:
        """将某次抓取的全部或指定条目记为已读，供后续 --only-unseen 增量去重。"""
        run_meta, all_items = self.runs.load_run(run_id)
        if item_ids:
            requested_ids = {raw_id.strip() for raw_id in item_ids if raw_id.strip()}
            target_items = [item for item in all_items if item.id in requested_ids]
        else:
            target_items = all_items

        newly_marked_count = self.seen.mark_seen(target_items)
        return {
            "run_id": run_meta.run_id,
            "marked": len(target_items),
            "newly_added": newly_marked_count,
            **self.seen.stats(),
        }

    def seen_stats(self) -> dict[str, Any]:
        """查询当前已读状态统计。"""
        return self.seen.stats()

    def clear_seen(self) -> dict[str, Any]:
        """重置清空全部已读记录。"""
        cleared_count = self.seen.clear()
        return {"cleared": cleared_count, **self.seen.stats()}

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
        """将快照中的全部、筛选后或指定条目导出到本地 Markdown / JSON 文件。"""
        run_meta, all_items = self.runs.load_run(run_id)
        selected_items = all_items

        if filter_spec is not None:
            seen_ids, seen_urls = self.seen.get_seen_keys()
            selected_items, _ = apply_filter(
                selected_items,
                filter_spec,
                seen_ids=seen_ids,
                seen_urls=seen_urls,
            )

        if item_ids:
            requested_ids = {raw_id.strip() for raw_id in item_ids if raw_id.strip()}
            selected_items = [item for item in selected_items if item.id in requested_ids]

        export_result = export_items(
            run_meta,
            selected_items,
            data_dir=self.data_dir,
            fmt=fmt,
            output_path=Path(output_path).expanduser() if output_path else None,
            include_comments=include_comments,
        )

        if mark_seen and selected_items:
            export_result["seen_added"] = self.seen.mark_seen(selected_items)

        return export_result

    # ------------------------------------------------------------------
    # 内部响应拼装辅助
    # ------------------------------------------------------------------

    @staticmethod
    def _format_query_response(
        *,
        run_meta: RunMeta,
        items: list[NormalizedItem],
        filter_stats: dict[str, Any],
        seen_ids: set[str],
        seen_urls: set[str],
        compact: bool,
        snippet_chars: int,
    ) -> dict[str, Any]:
        """统一格式化 fetch 与 filter_run 的返回结构（默认输出紧凑目录以节省 Token）。"""
        if compact:
            rendered_items = [
                item.to_compact(
                    snippet_chars=snippet_chars,
                    seen=(item.id in seen_ids or item.url in seen_urls),
                ).model_dump(mode="json")
                for item in items
            ]
        else:
            rendered_items = [item.model_dump(mode="json") for item in items]

        return {
            "run_id": run_meta.run_id,
            "meta": run_meta.model_dump(mode="json"),
            "filter_stats": filter_stats,
            "mode": "compact" if compact else "full",
            "returned_count": len(rendered_items),
            "items": rendered_items,
        }
