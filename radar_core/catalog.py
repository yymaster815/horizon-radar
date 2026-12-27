"""Persistent catalog management for config/sources.json and config/presets.json."""

from __future__ import annotations

import json
import os
import tempfile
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


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    """Write JSON atomically so interrupted runs never leave truncated config files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class SourceCatalog:
    """Loads, queries, and persistently mutates source and preset definitions."""

    def __init__(self, config_dir: Path | str = "config") -> None:
        self.config_dir = Path(config_dir)
        self.sources_path = self.config_dir / "sources.json"
        self.presets_path = self.config_dir / "presets.json"

    # ------------------------------------------------------------------
    # Sources: read
    # ------------------------------------------------------------------

    def load_sources_file(self) -> SourcesFile:
        if not self.sources_path.is_file():
            return SourcesFile()
        raw = json.loads(self.sources_path.read_text(encoding="utf-8"))
        return SourcesFile.model_validate(raw)

    def save_sources_file(self, sources_file: SourcesFile) -> None:
        _atomic_write_json(self.sources_path, sources_file.model_dump(mode="json"))

    def list_sources(
        self,
        *,
        enabled_only: bool = False,
        tag: str | None = None,
        source_type: str | None = None,
    ) -> list[SourceEntry]:
        items = self.load_sources_file().sources
        if enabled_only:
            items = [s for s in items if s.enabled]
        if tag:
            target = tag.strip().lower()
            items = [s for s in items if target in s.tags]
        if source_type:
            target_type = source_type.strip().lower()
            items = [s for s in items if s.type == target_type]
        return items

    def get_source(self, source_id: str) -> SourceEntry | None:
        key = source_id.strip().lower()
        for entry in self.load_sources_file().sources:
            if entry.id == key:
                return entry
        return None

    # ------------------------------------------------------------------
    # Sources: persistent mutations
    # ------------------------------------------------------------------

    def add_source(self, entry: SourceEntry, *, overwrite: bool = False) -> SourceEntry:
        data = self.load_sources_file()
        for idx, existing in enumerate(data.sources):
            if existing.id == entry.id:
                if not overwrite:
                    raise ValueError(
                        f"Source '{entry.id}' already exists (pass overwrite=True to replace)."
                    )
                data.sources[idx] = entry
                self.save_sources_file(data)
                return entry
        data.sources.append(entry)
        self.save_sources_file(data)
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
        key = source_id.strip().lower()
        data = self.load_sources_file()
        for idx, existing in enumerate(data.sources):
            if existing.id != key:
                continue
            updated_tags = list(existing.tags if tags is None else tags)
            if add_tags:
                for t in add_tags:
                    cleaned = t.strip().lower()
                    if cleaned and cleaned not in updated_tags:
                        updated_tags.append(cleaned)
            if remove_tags:
                drop = {t.strip().lower() for t in remove_tags}
                updated_tags = [t for t in updated_tags if t not in drop]

            updated_params = dict(existing.params) if merge_params else {}
            if params is not None:
                updated_params.update(params)

            updated = SourceEntry(
                id=existing.id,
                name=existing.name if name is None else name,
                type=existing.type,
                enabled=existing.enabled if enabled is None else enabled,
                tags=updated_tags,
                params=updated_params,
            )
            data.sources[idx] = updated
            self.save_sources_file(data)
            return updated
        raise KeyError(f"Source not found: {source_id!r}")

    def set_source_enabled(self, source_id: str, enabled: bool) -> SourceEntry:
        return self.update_source(source_id, enabled=enabled)

    def remove_source(self, source_id: str) -> SourceEntry:
        key = source_id.strip().lower()
        data = self.load_sources_file()
        for idx, existing in enumerate(data.sources):
            if existing.id == key:
                removed = data.sources.pop(idx)
                self.save_sources_file(data)
                return removed
        raise KeyError(f"Source not found: {source_id!r}")

    # ------------------------------------------------------------------
    # Presets: read & persistent mutations
    # ------------------------------------------------------------------

    def load_presets_file(self) -> PresetsFile:
        if not self.presets_path.is_file():
            return PresetsFile()
        raw = json.loads(self.presets_path.read_text(encoding="utf-8"))
        return PresetsFile.model_validate(raw)

    def save_presets_file(self, presets_file: PresetsFile) -> None:
        _atomic_write_json(self.presets_path, presets_file.model_dump(mode="json"))

    def list_presets(self) -> dict[str, PresetSpec]:
        return self.load_presets_file().presets

    def get_preset(self, name: str) -> PresetSpec | None:
        return self.load_presets_file().presets.get(name.strip().lower())

    def save_preset(self, name: str, preset: PresetSpec) -> tuple[str, PresetSpec]:
        key = name.strip().lower()
        if not key:
            raise ValueError("Preset name cannot be empty.")
        data = self.load_presets_file()
        data.presets[key] = preset
        self.save_presets_file(data)
        return key, preset

    def remove_preset(self, name: str) -> PresetSpec:
        key = name.strip().lower()
        data = self.load_presets_file()
        if key not in data.presets:
            raise KeyError(f"Preset not found: {name!r}")
        removed = data.presets.pop(key)
        self.save_presets_file(data)
        return removed

    def get_default_hours(self) -> int:
        return self.load_sources_file().default_hours

    def set_default_hours(self, hours: int) -> int:
        if isinstance(hours, bool) or not isinstance(hours, int) or hours <= 0:
            raise ValueError("default_hours must be a positive integer.")
        data = self.load_sources_file()
        data.default_hours = hours
        self.save_sources_file(data)
        return data.default_hours

    # ------------------------------------------------------------------
    # Runtime resolution (one-off request merged with optional preset)
    # ------------------------------------------------------------------

    def resolve_fetch_plan(
        self,
        request: FetchRequest,
    ) -> tuple[list[SourceEntry], int, FilterSpec, str | None, list[str]]:
        """Resolve a FetchRequest into concrete SourceEntries, hours, merged FilterSpec,
        effective search query, and effective search engines without mutating config files.
        """
        sources_file = self.load_sources_file()
        all_sources = sources_file.sources
        by_id = {s.id: s for s in all_sources}

        preset_spec: PresetSpec | None = None
        if request.preset:
            preset_spec = self.get_preset(request.preset)
            if preset_spec is None:
                available = ", ".join(sorted(self.list_presets().keys())) or "(none)"
                raise KeyError(
                    f"Unknown preset {request.preset!r}. Available presets: {available}"
                )

        # Effective window hours precedence:
        # 1. One-off request.hours
        # 2. Preset explicit hours
        # 3. Global default_hours from config/sources.json
        if request.hours is not None:
            effective_hours = request.hours
        elif preset_spec is not None and preset_spec.hours is not None:
            effective_hours = preset_spec.hours
        else:
            effective_hours = sources_file.default_hours

        # Effective search query and engines
        effective_search_query = (
            request.search_query
            if request.search_query is not None
            else (preset_spec.search_query if preset_spec else None)
        )
        effective_search_engines: list[str] = list(
            request.search_engines
            if request.search_query is not None
            else (preset_spec.search_engines if preset_spec and preset_spec.search_engines else request.search_engines)
        )

        # Source selection:
        # 1. Explicit request.sources / request.tags override preset selection.
        # 2. If neither request.sources nor request.tags is set, fall back to preset selection.
        # 3. If adhoc_rss_urls or search_query is passed with no explicit sources/tags/preset,
        #    run ONLY the ad-hoc targets (so AI can do pure fast search without pulling 17 feeds!).
        explicit_ids = [s.strip().lower() for s in request.sources if s.strip()]
        explicit_tags = {t.strip().lower() for t in request.tags if t.strip()}
        exclude_ids = {s.strip().lower() for s in request.exclude_sources if s.strip()}

        if preset_spec and not explicit_ids and not explicit_tags:
            explicit_ids = [s.strip().lower() for s in preset_spec.sources if s.strip()]
            explicit_tags = {t.strip().lower() for t in preset_spec.tags if t.strip()}
            exclude_ids |= {s.strip().lower() for s in preset_spec.exclude_sources if s.strip()}
        elif preset_spec:
            exclude_ids |= {s.strip().lower() for s in preset_spec.exclude_sources if s.strip()}

        selected: list[SourceEntry] = []
        selected_ids: set[str] = set()

        def _add(entry: SourceEntry) -> None:
            if entry.id not in exclude_ids and entry.id not in selected_ids:
                selected.append(entry)
                selected_ids.add(entry.id)

        if explicit_ids or explicit_tags:
            for sid in explicit_ids:
                if sid not in by_id:
                    raise KeyError(f"Unknown source id: {sid!r}")
                _add(by_id[sid])
            if explicit_tags:
                for entry in all_sources:
                    if not entry.enabled:
                        continue
                    if explicit_tags.intersection(entry.tags):
                        _add(entry)
        elif not request.adhoc_rss_urls and not effective_search_query:
            # Default: all enabled sources in catalog
            for entry in all_sources:
                if entry.enabled:
                    _add(entry)

        # Merge preset default_filter with request.filter (request overrides non-default values)
        if preset_spec:
            merged_data = preset_spec.default_filter.model_dump()
            override_data = request.filter.model_dump(exclude_unset=True)
            merged_data.update(override_data)
            effective_filter = FilterSpec.model_validate(merged_data)
        else:
            effective_filter = request.filter

        return (
            selected,
            effective_hours,
            effective_filter,
            effective_search_query,
            effective_search_engines,
        )
