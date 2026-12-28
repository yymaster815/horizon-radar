"""按需网页正文提取模块（复用上游 Horizon 的本地 TrafilaturaExtractor，无需 API Key）。"""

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
    """并发抓取任意网页链接并提取干净正文，单条失败不影响其余链接。"""
    ensure_horizon_importable(horizon_path)
    from src.extractors.trafilatura import TrafilaturaExtractor
    from src.models import TrafilaturaExtractorConfig

    extractor = TrafilaturaExtractor(TrafilaturaExtractorConfig())

    async def extract_single_url(http_client: httpx.AsyncClient, url: str) -> dict[str, Any]:
        try:
            extracted_text = await extractor.extract(url, http_client)
            if not extracted_text:
                return {
                    "url": url,
                    "ok": False,
                    "chars": 0,
                    "text": None,
                    "error": "No extractable main content returned",
                }

            was_truncated = False
            if max_chars is not None and len(extracted_text) > max_chars:
                extracted_text = extracted_text[:max_chars].rstrip() + "…"
                was_truncated = True

            return {
                "url": url,
                "ok": True,
                "chars": len(extracted_text),
                "truncated": was_truncated,
                "text": extracted_text,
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

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as http_client:
        return list(await asyncio.gather(*(extract_single_url(http_client, url) for url in urls)))


async def enrich_items_with_fulltext(
    items: list[NormalizedItem],
    *,
    force: bool = False,
    min_existing_chars: int = 400,
    timeout: float = 25.0,
    horizon_path: str | None = None,
) -> tuple[list[NormalizedItem], dict[str, Any]]:
    """仅对正文缺失或过短的选中条目按需抓取网页全文，节省抓取耗时与上下文 Token。"""
    items_needing_fulltext: list[NormalizedItem] = []
    for item in items:
        existing_content_length = len(strip_html(item.content))
        if force or existing_content_length < min_existing_chars:
            items_needing_fulltext.append(item)

    if not items_needing_fulltext:
        return items, {"attempted": 0, "succeeded": 0, "failed": 0}

    extraction_results = await extract_urls(
        [item.url for item in items_needing_fulltext],
        timeout=timeout,
        horizon_path=horizon_path,
    )

    succeeded_count = 0
    failed_count = 0
    for item, extraction_result in zip(items_needing_fulltext, extraction_results):
        if extraction_result["ok"] and extraction_result["text"]:
            item.content = extraction_result["text"]
            item.metadata["fulltext_extracted"] = True
            succeeded_count += 1
        else:
            failed_count += 1

    return items, {
        "attempted": len(items_needing_fulltext),
        "succeeded": succeeded_count,
        "failed": failed_count,
    }
