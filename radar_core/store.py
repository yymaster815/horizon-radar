"""Local run snapshot cache (Fetch Once, Filter Many) and incremental seen-state store."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import NormalizedItem, RunMeta


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class RunStore:
    """Persists raw fetch snapshots under data/runs/<run_id>/ so AI can filter/inspect repeatedly."""

    def __init__(self, data_dir: Path | str = "data") -> None:
        self.data_dir = Path(data_dir)
        self.runs_dir = self.data_dir / "runs"

    def _resolve_run_id(self, run_id: str) -> str:
        if run_id.strip().lower() == "latest":
            runs = self.list_runs(limit=1)
            if not runs:
                raise FileNotFoundError("No fetch runs found yet. Run `radar fetch` first.")
            return runs[0].run_id
        return run_id.strip()

    def save_run(self, meta: RunMeta, items: list[NormalizedItem]) -> Path:
        run_dir = self.runs_dir / meta.run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_json(run_dir / "meta.json", meta.model_dump(mode="json"))
        _atomic_write_json(
            run_dir / "items.json",
            [item.model_dump(mode="json") for item in items],
        )
        return run_dir

    def load_run(self, run_id: str) -> tuple[RunMeta, list[NormalizedItem]]:
        resolved = self._resolve_run_id(run_id)
        run_dir = self.runs_dir / resolved
        meta_path = run_dir / "meta.json"
        items_path = run_dir / "items.json"
        if not meta_path.is_file() or not items_path.is_file():
            raise FileNotFoundError(f"Run snapshot not found: {resolved!r}")
        meta = RunMeta.model_validate(json.loads(meta_path.read_text(encoding="utf-8")))
        raw_items = json.loads(items_path.read_text(encoding="utf-8"))
        items = [NormalizedItem.model_validate(row) for row in raw_items]
        return meta, items

    def save_items(self, run_id: str, items: list[NormalizedItem]) -> None:
        resolved = self._resolve_run_id(run_id)
        items_path = self.runs_dir / resolved / "items.json"
        _atomic_write_json(
            items_path,
            [item.model_dump(mode="json") for item in items],
        )

    def list_runs(self, limit: int = 20) -> list[RunMeta]:
        if not self.runs_dir.is_dir():
            return []
        metas: list[RunMeta] = []
        for child in self.runs_dir.iterdir():
            meta_path = child / "meta.json"
            if child.is_dir() and meta_path.is_file():
                try:
                    metas.append(
                        RunMeta.model_validate(json.loads(meta_path.read_text(encoding="utf-8")))
                    )
                except Exception:
                    continue
        metas.sort(key=lambda m: m.fetched_at, reverse=True)
        return metas[:limit]


class SeenStore:
    """Tracks item IDs and URLs already consumed/archived to support incremental deduplication."""

    def __init__(self, data_dir: Path | str = "data") -> None:
        self.data_dir = Path(data_dir)
        self.state_path = self.data_dir / "state" / "seen.json"

    def _load(self) -> dict[str, dict[str, Any]]:
        if not self.state_path.is_file():
            return {}
        data = json.loads(self.state_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "items" in data and isinstance(data["items"], dict):
            return data["items"]
        return {}

    def _save(self, entries: dict[str, dict[str, Any]]) -> None:
        payload = {
            "version": 1,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "count": len(entries),
            "items": entries,
        }
        _atomic_write_json(self.state_path, payload)

    def get_seen_keys(self) -> tuple[set[str], set[str]]:
        entries = self._load()
        ids = set(entries.keys())
        urls = {str(v.get("url")) for v in entries.values() if v.get("url")}
        return ids, urls

    def mark_seen(self, items: list[NormalizedItem]) -> int:
        entries = self._load()
        now = datetime.now(timezone.utc).isoformat()
        added = 0
        for item in items:
            if item.id not in entries:
                added += 1
            entries[item.id] = {
                "seen_at": now,
                "url": item.url,
                "title": item.title,
                "source_id": item.source_id,
            }
        self._save(entries)
        return added

    def stats(self) -> dict[str, Any]:
        entries = self._load()
        return {
            "state_path": str(self.state_path),
            "seen_count": len(entries),
        }

    def clear(self) -> int:
        entries = self._load()
        count = len(entries)
        self._save({})
        return count
