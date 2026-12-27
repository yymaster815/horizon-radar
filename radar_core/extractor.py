"""On-demand webpage fulltext extraction reusing Horizon's TrafilaturaExtractor."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from .fetcher import ensure_horizon_importable
from .models import NormalizedItem, strip_html


async def extract_urls(
    urls: list[str],
    *,
    timeout: float = 25.0,
    max_chars: int | None = None,
    horizon_path: str | None = None,
) -> list[dict[str, Any]]:
    """Extract clean article text from arbitrary URLs concurrently via Horizon's TrafilaturaExtractor."""
    ensure_horizon_importable(horizon_path)
    from src.extractors.trafilatura import TrafilaturaExtractor
    from src.models import TrafilaturaExtractorConfig

    extractor = TrafilaturaExtractor(TrafilaturaExtractorConfig())

    async def _one(client: httpx.AsyncClient, url: str) -> dict[str, Any]:
        try:
            text = await extractor.extract(url, client)
            if not text:
                return {
                    "url": url,
                    "ok": False,
                    "chars": 0,
                    "text": None,
                    "error": "No extractable main content returned",
                }
            truncated = False
            if max_chars is not None and len(text) > max_chars:
                text = text[:max_chars].rstrip() + "…"
                truncated = True
            return {
                "url": url,
                "ok": True,
                "chars": len(text),
                "truncated": truncated,
                "text": text,
                "error": None,
            }
        except Exception as exc:
            return {
                "url": url,
                "ok": False,
                "chars": 0,
                "text": None,
                "error": f"{type(exc).__name__}: {exc}",
            }

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        return list(await asyncio.gather(*(_one(client, u) for u in urls)))


async def enrich_items_with_fulltext(
    items: list[NormalizedItem],
    *,
    force: bool = False,
    min_existing_chars: int = 400,
    timeout: float = 25.0,
    horizon_path: str | None = None,
) -> tuple[list[NormalizedItem], dict[str, Any]]:
    """Populate missing or short `content` on selected items only (saving time & tokens)."""
    targets: list[NormalizedItem] = []
    for item in items:
        existing_len = len(strip_html(item.content))
        if force or existing_len < min_existing_chars:
            targets.append(item)

    if not targets:
        return items, {"attempted": 0, "succeeded": 0, "failed": 0}

    results = await extract_urls(
        [item.url for item in targets],
        timeout=timeout,
        horizon_path=horizon_path,
    )

    succeeded = 0
    failed = 0
    for item, res in zip(targets, results):
        if res["ok"] and res["text"]:
            item.content = res["text"]
            item.metadata["fulltext_extracted"] = True
            succeeded += 1
        else:
            failed += 1

    return items, {
        "attempted": len(targets),
        "succeeded": succeeded,
        "failed": failed,
    }
