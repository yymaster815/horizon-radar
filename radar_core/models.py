"""Core Pydantic schemas for horizon-radar (zero LLM dependencies)."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from html import unescape
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator

SourceKind = Literal[
    "rss",
    "hackernews",
    "telegram",
    "google_news",
    "gdelt",
    "github",
    "reddit",
    "twitter",
    "openbb",
]

SearchEngineKind = Literal["google_news", "gdelt", "twitter"]

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")


def strip_html(text: str | None) -> str:
    """Convert raw HTML fragments from RSS/feeds into clean compact plain text."""
    if not text:
        return ""
    plain = unescape(_HTML_TAG_RE.sub(" ", text))
    return _WHITESPACE_RE.sub(" ", plain).strip()


class SourceEntry(BaseModel):
    """One registered data source in config/sources.json."""

    id: str
    name: str
    type: SourceKind
    enabled: bool = True
    tags: list[str] = Field(default_factory=list)
    params: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not _SLUG_RE.fullmatch(cleaned):
            raise ValueError(
                f"Invalid source id {value!r}: must match ^[a-z0-9][a-z0-9_-]{{0,63}}$"
            )
        return cleaned

    @field_validator("tags")
    @classmethod
    def normalize_tags(cls, value: list[str]) -> list[str]:
        seen: set[str] = set()
        normalized: list[str] = []
        for tag in value:
            cleaned = tag.strip().lower()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                normalized.append(cleaned)
        return normalized


class SourcesFile(BaseModel):
    """Schema for config/sources.json."""

    version: int = 1
    default_hours: int = Field(default=24, gt=0)
    sources: list[SourceEntry] = Field(default_factory=list)


class FilterSpec(BaseModel):
    """Deterministic code-level filtering, sorting, and pagination rules."""

    sources: list[str] = Field(default_factory=list)
    exclude_sources: list[str] = Field(default_factory=list)
    source_types: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    tags_match: Literal["any", "all"] = "any"
    include_keywords: list[str] = Field(default_factory=list)
    keyword_match: Literal["any", "all"] = "any"
    exclude_keywords: list[str] = Field(default_factory=list)
    regex: Optional[str] = None
    search_in_comments: bool = False
    min_score: Optional[int] = None
    has_comments: Optional[bool] = None
    published_after: Optional[datetime] = None
    published_before: Optional[datetime] = None
    only_unseen: bool = False
    sort_by: Literal["published_at", "score", "comments", "source"] = "published_at"
    sort_desc: bool = True
    offset: int = Field(default=0, ge=0)
    limit: Optional[int] = Field(default=None, gt=0)


class PresetSpec(BaseModel):
    """Reusable direction/topic preset stored in config/presets.json."""

    description: str = ""
    hours: Optional[int] = Field(default=None, gt=0)
    sources: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    exclude_sources: list[str] = Field(default_factory=list)
    search_query: Optional[str] = None
    search_engines: list[SearchEngineKind] = Field(default_factory=list)
    default_filter: FilterSpec = Field(default_factory=FilterSpec)


class PresetsFile(BaseModel):
    """Schema for config/presets.json."""

    version: int = 1
    presets: dict[str, PresetSpec] = Field(default_factory=dict)


class FetchRequest(BaseModel):
    """One-off runtime fetch and filter instruction issued by an AI assistant or user.

    Never mutates config/sources.json or config/presets.json.
    """

    preset: Optional[str] = None
    sources: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    exclude_sources: list[str] = Field(default_factory=list)
    adhoc_rss_urls: list[str] = Field(default_factory=list)
    search_query: Optional[str] = None
    search_engines: list[SearchEngineKind] = Field(default_factory=lambda: ["google_news"])
    search_language: str = "en"
    search_country: str = "US"
    search_max_results: int = Field(default=30, gt=0, le=200)
    hours: Optional[int] = Field(default=None, gt=0)
    filter: FilterSpec = Field(default_factory=FilterSpec)
    snippet_chars: int = Field(default=200, ge=40, le=2000)
    extract_fulltext: bool = False
    mark_seen: bool = False


class CommentItem(BaseModel):
    """Normalized community comment."""

    author: Optional[str] = None
    text: str
    score: Optional[int] = None
    replies: Optional[int] = None


class CompactItem(BaseModel):
    """Token-efficient manifest row returned to AI for fast triage and selection."""

    id: str
    source_id: str
    source_name: str
    source_type: str
    tags: list[str] = Field(default_factory=list)
    title: str
    url: str
    author: Optional[str] = None
    published_at: datetime
    score: Optional[int] = None
    comment_count: int = 0
    has_content: bool = False
    content_chars: int = 0
    seen: bool = False
    snippet: str = ""


class NormalizedItem(BaseModel):
    """Full normalized item cached in a local run snapshot."""

    id: str
    source_id: str
    source_name: str
    source_type: str
    tags: list[str] = Field(default_factory=list)
    title: str
    url: str
    author: Optional[str] = None
    published_at: datetime
    fetched_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    score: Optional[int] = None
    content: Optional[str] = None
    comments: list[CommentItem] = Field(default_factory=list)
    comment_count: int = 0
    metadata: dict[str, Any] = Field(default_factory=dict)

    def to_compact(self, snippet_chars: int = 200, seen: bool = False) -> CompactItem:
        plain = strip_html(self.content)
        if len(plain) > snippet_chars:
            snippet = plain[: max(0, snippet_chars - 1)].rstrip() + "…"
        else:
            snippet = plain
        return CompactItem(
            id=self.id,
            source_id=self.source_id,
            source_name=self.source_name,
            source_type=self.source_type,
            tags=list(self.tags),
            title=self.title,
            url=self.url,
            author=self.author,
            published_at=self.published_at,
            score=self.score,
            comment_count=self.comment_count,
            has_content=bool(plain),
            content_chars=len(plain),
            seen=seen,
            snippet=snippet,
        )


class SourceOutcomeSummary(BaseModel):
    """Fetch status diagnostic for one source family."""

    source: str
    status: str
    item_count: int
    error: Optional[str] = None
    failures: dict[str, str] = Field(default_factory=dict)


class RunMeta(BaseModel):
    """Metadata saved for every fetch run snapshot."""

    run_id: str
    fetched_at: datetime
    since: datetime
    window_hours: int
    status: str
    preset: Optional[str] = None
    selected_sources: list[str] = Field(default_factory=list)
    search_query: Optional[str] = None
    raw_before_merge: int = 0
    deduped_count: int = 0
    outcomes: list[SourceOutcomeSummary] = Field(default_factory=list)
