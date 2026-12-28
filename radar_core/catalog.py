"""持久化目录与配置管理（负责读写 config/sources.json 与 config/presets.json）。

本模块严格区分两类职责：
1. 持久化修改：增删改启停信息源、保存/删除专题预设、修改全局默认抓取时间窗。
2. 只读执行计划解析：将单次 FetchRequest 与可选专题预设合并，绝不改写磁盘配置。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .models import (
    FetchRequest,
    FilterSpec,
    PresetSpec,
    PresetsFile,
    SourceEntry,
    SourcesFile,
)
from .store import write_json_atomically


class SourceCatalog:
    """加载、查询、持久化维护信息源与专题预设，并负责解析单次抓取计划。"""

    def __init__(self, config_dir: Path | str = "config") -> None:
        self.config_dir = Path(config_dir)
        self.sources_path = self.config_dir / "sources.json"
        self.presets_path = self.config_dir / "presets.json"

    # ------------------------------------------------------------------
    # 信息源：只读查询
    # ------------------------------------------------------------------

    def load_sources_file(self) -> SourcesFile:
        """读取并校验 config/sources.json；文件不存在时返回空默认配置。"""
        if not self.sources_path.is_file():
            return SourcesFile()
        raw_document = json.loads(self.sources_path.read_text(encoding="utf-8"))
        return SourcesFile.model_validate(raw_document)

    def save_sources_file(self, sources_file: SourcesFile) -> None:
        """将完整信息源配置文件原子写入磁盘。"""
        write_json_atomically(self.sources_path, sources_file.model_dump(mode="json"))

    def list_sources(
        self,
        *,
        enabled_only: bool = False,
        tag: str | None = None,
        source_type: str | None = None,
    ) -> list[SourceEntry]:
        """按启用状态、标签或渠道类型列出已注册的信息源。"""
        matching_sources = self.load_sources_file().sources
        if enabled_only:
            matching_sources = [source for source in matching_sources if source.enabled]
        if tag:
            normalized_tag = tag.strip().lower()
            matching_sources = [
                source for source in matching_sources if normalized_tag in source.tags
            ]
        if source_type:
            normalized_type = source_type.strip().lower()
            matching_sources = [
                source for source in matching_sources if source.type == normalized_type
            ]
        return matching_sources

    def get_source(self, source_id: str) -> SourceEntry | None:
        """按 ID（忽略大小写）查找单个信息源，不存在则返回 None。"""
        normalized_source_id = source_id.strip().lower()
        for source in self.load_sources_file().sources:
            if source.id == normalized_source_id:
                return source
        return None

    # ------------------------------------------------------------------
    # 信息源：持久化增删改
    # ------------------------------------------------------------------

    def add_source(self, entry: SourceEntry, *, overwrite: bool = False) -> SourceEntry:
        """向 config/sources.json 新增信息源；默认拒绝重复 ID，传 overwrite=True 时覆盖。"""
        sources_document = self.load_sources_file()
        for source_index, existing_source in enumerate(sources_document.sources):
            if existing_source.id == entry.id:
                if not overwrite:
                    raise ValueError(
                        f"Source '{entry.id}' already exists (pass overwrite=True to replace)."
                    )
                sources_document.sources[source_index] = entry
                self.save_sources_file(sources_document)
                return entry

        sources_document.sources.append(entry)
        self.save_sources_file(sources_document)
        return entry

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
    ) -> SourceEntry:
        """持久化更新指定信息源的名称、启停状态、标签或抓取参数。"""
        normalized_source_id = source_id.strip().lower()
        sources_document = self.load_sources_file()

        for source_index, existing_source in enumerate(sources_document.sources):
            if existing_source.id != normalized_source_id:
                continue

            # 合并标签：若显式传入 tags 则整体替换，随后再叠加 add_tags 与 remove_tags
            updated_tags = list(existing_source.tags if tags is None else tags)
            if add_tags:
                for raw_tag in add_tags:
                    cleaned_tag = raw_tag.strip().lower()
                    if cleaned_tag and cleaned_tag not in updated_tags:
                        updated_tags.append(cleaned_tag)
            if remove_tags:
                tags_to_remove = {raw_tag.strip().lower() for raw_tag in remove_tags}
                updated_tags = [tag for tag in updated_tags if tag not in tags_to_remove]

            # 合并抓取参数：默认做增量合入，merge_params=False 时整块替换
            updated_params = dict(existing_source.params) if merge_params else {}
            if params is not None:
                updated_params.update(params)

            updated_source = SourceEntry(
                id=existing_source.id,
                name=existing_source.name if name is None else name,
                type=existing_source.type,
                enabled=existing_source.enabled if enabled is None else enabled,
                tags=updated_tags,
                params=updated_params,
            )
            sources_document.sources[source_index] = updated_source
            self.save_sources_file(sources_document)
            return updated_source

        raise KeyError(f"Source not found: {source_id!r}")

    def set_source_enabled(self, source_id: str, enabled: bool) -> SourceEntry:
        """快捷启用或禁用指定信息源。"""
        return self.update_source(source_id, enabled=enabled)

    def remove_source(self, source_id: str) -> SourceEntry:
        """从 config/sources.json 中永久删除指定信息源。"""
        normalized_source_id = source_id.strip().lower()
        sources_document = self.load_sources_file()
        for source_index, existing_source in enumerate(sources_document.sources):
            if existing_source.id == normalized_source_id:
                removed_source = sources_document.sources.pop(source_index)
                self.save_sources_file(sources_document)
                return removed_source
        raise KeyError(f"Source not found: {source_id!r}")

    # ------------------------------------------------------------------
    # 专题预设与全局设置：读写与持久化修改
    # ------------------------------------------------------------------

    def load_presets_file(self) -> PresetsFile:
        """读取并校验 config/presets.json；文件不存在时返回空预设集合。"""
        if not self.presets_path.is_file():
            return PresetsFile()
        raw_document = json.loads(self.presets_path.read_text(encoding="utf-8"))
        return PresetsFile.model_validate(raw_document)

    def save_presets_file(self, presets_file: PresetsFile) -> None:
        """将专题预设配置文件原子写入磁盘。"""
        write_json_atomically(self.presets_path, presets_file.model_dump(mode="json"))

    def list_presets(self) -> dict[str, PresetSpec]:
        """返回全部已保存的专题预设字典。"""
        return self.load_presets_file().presets

    def get_preset(self, name: str) -> PresetSpec | None:
        """按名称（忽略大小写）获取单个专题预设。"""
        return self.load_presets_file().presets.get(name.strip().lower())

    def save_preset(self, name: str, preset: PresetSpec) -> tuple[str, PresetSpec]:
        """新增或覆盖保存一个专题预设。"""
        preset_key = name.strip().lower()
        if not preset_key:
            raise ValueError("Preset name cannot be empty.")
        presets_document = self.load_presets_file()
        presets_document.presets[preset_key] = preset
        self.save_presets_file(presets_document)
        return preset_key, preset

    def remove_preset(self, name: str) -> PresetSpec:
        """永久删除指定专题预设。"""
        preset_key = name.strip().lower()
        presets_document = self.load_presets_file()
        if preset_key not in presets_document.presets:
            raise KeyError(f"Preset not found: {name!r}")
        removed_preset = presets_document.presets.pop(preset_key)
        self.save_presets_file(presets_document)
        return removed_preset

    def get_default_hours(self) -> int:
        """获取全局默认抓取时间窗口（单位：小时）。"""
        return self.load_sources_file().default_hours

    def set_default_hours(self, hours: int) -> int:
        """永久修改全局默认抓取时间窗口（仅接受正整数）。"""
        if isinstance(hours, bool) or not isinstance(hours, int) or hours <= 0:
            raise ValueError("default_hours must be a positive integer.")
        sources_document = self.load_sources_file()
        sources_document.default_hours = hours
        self.save_sources_file(sources_document)
        return sources_document.default_hours

    # ------------------------------------------------------------------
    # 运行时只读解析（将单次请求与可选专题预设合并为具体执行计划）
    # ------------------------------------------------------------------

    def resolve_fetch_plan(
        self,
        request: FetchRequest,
    ) -> tuple[list[SourceEntry], int, FilterSpec, str | None, list[str]]:
        """解析单次抓取计划，返回（选中源列表, 生效小时数, 合并过滤规则, 搜索词, 搜索引擎列表）。

        整个解析过程完全只读，绝不修改 config/ 下的任何文件。
        """
        sources_document = self.load_sources_file()
        all_sources = sources_document.sources
        sources_by_id = {source.id: source for source in all_sources}

        preset_spec: PresetSpec | None = None
        if request.preset:
            preset_spec = self.get_preset(request.preset)
            if preset_spec is None:
                available_presets = ", ".join(sorted(self.list_presets().keys())) or "(none)"
                raise KeyError(
                    f"Unknown preset {request.preset!r}. Available presets: {available_presets}"
                )

        # 抓取时间窗口优先级：单次请求 hours > 专题预设 hours > 全局 default_hours
        if request.hours is not None:
            effective_window_hours = request.hours
        elif preset_spec is not None and preset_spec.hours is not None:
            effective_window_hours = preset_spec.hours
        else:
            effective_window_hours = sources_document.default_hours

        # 动态搜索词与搜索引擎：单次请求优先，未指定时回退到专题预设配置
        effective_search_query = (
            request.search_query
            if request.search_query is not None
            else (preset_spec.search_query if preset_spec else None)
        )
        effective_search_engines: list[str] = list(
            request.search_engines
            if request.search_query is not None
            else (
                preset_spec.search_engines
                if preset_spec and preset_spec.search_engines
                else request.search_engines
            )
        )

        # 信息源选择规则：
        # 1. 若单次请求显式传了 sources 或 tags，则以单次请求为准（覆盖专题的源范围）。
        # 2. 否则若指定了专题预设，则使用专题预设里的 sources / tags。
        # 3. 若仅传了临时 RSS 或搜索词且未选源/标签/专题，则只抓临时目标，避免误拉全量订阅源。
        explicit_source_ids = [source_id.strip().lower() for source_id in request.sources if source_id.strip()]
        explicit_tags = {tag.strip().lower() for tag in request.tags if tag.strip()}
        excluded_source_ids = {
            source_id.strip().lower() for source_id in request.exclude_sources if source_id.strip()
        }

        if preset_spec and not explicit_source_ids and not explicit_tags:
            explicit_source_ids = [
                source_id.strip().lower() for source_id in preset_spec.sources if source_id.strip()
            ]
            explicit_tags = {tag.strip().lower() for tag in preset_spec.tags if tag.strip()}
            excluded_source_ids |= {
                source_id.strip().lower()
                for source_id in preset_spec.exclude_sources
                if source_id.strip()
            }
        elif preset_spec:
            excluded_source_ids |= {
                source_id.strip().lower()
                for source_id in preset_spec.exclude_sources
                if source_id.strip()
            }

        selected_sources: list[SourceEntry] = []
        selected_source_ids: set[str] = set()

        def add_source_if_eligible(source: SourceEntry) -> None:
            if source.id not in excluded_source_ids and source.id not in selected_source_ids:
                selected_sources.append(source)
                selected_source_ids.add(source.id)

        if explicit_source_ids or explicit_tags:
            # 显式指定的 source_id 即便当前处于 disabled 状态，也允许在本次临时抓取中运行
            for source_id in explicit_source_ids:
                if source_id not in sources_by_id:
                    raise KeyError(f"Unknown source id: {source_id!r}")
                add_source_if_eligible(sources_by_id[source_id])
            if explicit_tags:
                for source in all_sources:
                    if source.enabled and explicit_tags.intersection(source.tags):
                        add_source_if_eligible(source)
        elif not request.adhoc_rss_urls and not effective_search_query:
            # 未指定任何范围与临时目标时，默认抓取所有已启用的源
            for source in all_sources:
                if source.enabled:
                    add_source_if_eligible(source)

        # 合并过滤规则：以专题的 default_filter 为底，仅用单次请求中显式设置的字段覆盖
        if preset_spec:
            merged_filter_fields = preset_spec.default_filter.model_dump()
            explicit_override_fields = request.filter.model_dump(exclude_unset=True)
            merged_filter_fields.update(explicit_override_fields)
            effective_filter = FilterSpec.model_validate(merged_filter_fields)
        else:
            effective_filter = request.filter

        return (
            selected_sources,
            effective_window_hours,
            effective_filter,
            effective_search_query,
            effective_search_engines,
        )
