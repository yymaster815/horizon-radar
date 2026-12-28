"""本地抓取快照缓存（抓一次、反复筛）与已读增量去重状态存储。"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import NormalizedItem, RunMeta


def write_json_atomically(file_path: Path, payload: Any) -> None:
    """原子写入 JSON 文件：先写同目录临时文件再替换，避免中途异常导致文件损坏或截断。"""
    file_path.parent.mkdir(parents=True, exist_ok=True)
    temp_file_descriptor, temp_file_path = tempfile.mkstemp(
        prefix=f".{file_path.name}.",
        suffix=".tmp",
        dir=str(file_path.parent),
    )
    try:
        with os.fdopen(temp_file_descriptor, "w", encoding="utf-8") as file_handle:
            json.dump(payload, file_handle, ensure_ascii=False, indent=2)
            file_handle.write("\n")
        os.replace(temp_file_path, file_path)
    except Exception:
        try:
            os.unlink(temp_file_path)
        except OSError:
            pass
        raise


class RunStore:
    """管理 data/runs/<run_id>/ 下的本地抓取快照，支持后续零网络请求重复过滤与按需读全文。"""

    def __init__(self, data_dir: Path | str = "data") -> None:
        self.data_dir = Path(data_dir)
        self.runs_dir = self.data_dir / "runs"

    def _resolve_run_id(self, requested_run_id: str) -> str:
        """将 'latest' 解析为最近一次抓取的 run_id，否则原样返回清理后的 ID。"""
        if requested_run_id.strip().lower() == "latest":
            recent_runs = self.list_runs(limit=1)
            if not recent_runs:
                raise FileNotFoundError("No fetch runs found yet. Run `radar fetch` first.")
            return recent_runs[0].run_id
        return requested_run_id.strip()

    def save_run(self, run_meta: RunMeta, items: list[NormalizedItem]) -> Path:
        """将本次抓取的元信息（meta.json）和完整条目列表（items.json）持久化到本地快照目录。"""
        run_dir = self.runs_dir / run_meta.run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        write_json_atomically(run_dir / "meta.json", run_meta.model_dump(mode="json"))
        write_json_atomically(
            run_dir / "items.json",
            [item.model_dump(mode="json") for item in items],
        )
        return run_dir

    def load_run(self, run_id: str) -> tuple[RunMeta, list[NormalizedItem]]:
        """读取指定 run_id（支持 'latest'）对应的元信息与全部条目。"""
        resolved_run_id = self._resolve_run_id(run_id)
        run_dir = self.runs_dir / resolved_run_id
        meta_path = run_dir / "meta.json"
        items_path = run_dir / "items.json"

        if not meta_path.is_file() or not items_path.is_file():
            raise FileNotFoundError(f"Run snapshot not found: {resolved_run_id!r}")

        run_meta = RunMeta.model_validate(json.loads(meta_path.read_text(encoding="utf-8")))
        raw_items = json.loads(items_path.read_text(encoding="utf-8"))
        items = [NormalizedItem.model_validate(raw_item) for raw_item in raw_items]
        return run_meta, items

    def save_items(self, run_id: str, items: list[NormalizedItem]) -> None:
        """回写更新后的条目列表（例如按需抽取网页全文后将正文回填到快照缓存中）。"""
        resolved_run_id = self._resolve_run_id(run_id)
        items_path = self.runs_dir / resolved_run_id / "items.json"
        write_json_atomically(
            items_path,
            [item.model_dump(mode="json") for item in items],
        )

    def list_runs(self, limit: int = 20) -> list[RunMeta]:
        """按抓取时间倒序列出最近的本地快照元信息，自动跳过损坏的目录。"""
        if not self.runs_dir.is_dir():
            return []

        run_metas: list[RunMeta] = []
        for child_dir in self.runs_dir.iterdir():
            meta_path = child_dir / "meta.json"
            if child_dir.is_dir() and meta_path.is_file():
                try:
                    raw_meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    run_metas.append(RunMeta.model_validate(raw_meta))
                except Exception:
                    continue

        run_metas.sort(key=lambda meta: meta.fetched_at, reverse=True)
        return run_metas[:limit]


class SeenStore:
    """记录已读/已归档条目的 ID 与 URL（存于 data/state/seen.json），支撑增量去重。"""

    def __init__(self, data_dir: Path | str = "data") -> None:
        self.data_dir = Path(data_dir)
        self.state_path = self.data_dir / "state" / "seen.json"

    def _load_seen_entries(self) -> dict[str, dict[str, Any]]:
        """读取已读记录字典；文件不存在或结构异常时安全回退为空字典。"""
        if not self.state_path.is_file():
            return {}
        raw_state = json.loads(self.state_path.read_text(encoding="utf-8"))
        if isinstance(raw_state, dict) and isinstance(raw_state.get("items"), dict):
            return raw_state["items"]
        return {}

    def _save_seen_entries(self, seen_entries: dict[str, dict[str, Any]]) -> None:
        """将已读记录连同更新时间与总数一起原子写入磁盘。"""
        payload = {
            "version": 1,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "count": len(seen_entries),
            "items": seen_entries,
        }
        write_json_atomically(self.state_path, payload)

    def get_seen_keys(self) -> tuple[set[str], set[str]]:
        """返回所有已读条目的 ID 集合与 URL 集合，方便过滤器 O(1) 查重。"""
        seen_entries = self._load_seen_entries()
        seen_ids = set(seen_entries.keys())
        seen_urls = {
            str(entry_data.get("url"))
            for entry_data in seen_entries.values()
            if entry_data.get("url")
        }
        return seen_ids, seen_urls

    def mark_seen(self, items: list[NormalizedItem]) -> int:
        """将给定条目记为已读（幂等操作），返回本次新增标记的条目数。"""
        seen_entries = self._load_seen_entries()
        marked_at = datetime.now(timezone.utc).isoformat()
        newly_added_count = 0

        for item in items:
            if item.id not in seen_entries:
                newly_added_count += 1
            seen_entries[item.id] = {
                "seen_at": marked_at,
                "url": item.url,
                "title": item.title,
                "source_id": item.source_id,
            }

        self._save_seen_entries(seen_entries)
        return newly_added_count

    def stats(self) -> dict[str, Any]:
        """返回已读状态文件路径与累计已读条目数。"""
        seen_entries = self._load_seen_entries()
        return {
            "state_path": str(self.state_path),
            "seen_count": len(seen_entries),
        }

    def clear(self) -> int:
        """清空全部已读记录，返回清空前原有条数。"""
        existing_entries = self._load_seen_entries()
        cleared_count = len(existing_entries)
        self._save_seen_entries({})
        return cleared_count
