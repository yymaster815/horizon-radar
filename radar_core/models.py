"""核心数据模型定义（基于 Pydantic，全程零 LLM 依赖）。

本模块统一约定了配置结构（信息源、专题预设）、单次抓取/过滤指令，
以及本地缓存快照与紧凑摘要目录的数据格式。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from html import unescape
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator

# 支持的数据源渠道类型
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

# 支持单次临时搜索的引擎类型
SearchEngineKind = Literal["google_news", "gdelt", "twitter"]

# 信息源 ID 仅允许小写字母/数字开头，后续可包含横杠或下划线，便于在 CLI 与配置中稳定引用
VALID_SOURCE_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
HTML_TAG_PATTERN = re.compile(r"<[^>]+>")
MARKDOWN_LINK_PATTERN = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
CONSECUTIVE_WHITESPACE_PATTERN = re.compile(r"\s+")


def strip_html(raw_html_text: str | None) -> str:
    """将 RSS 或网页片段中的 HTML 标签剥离，并折叠多余空白为单行纯文本。"""
    if not raw_html_text:
        return ""
    plain_text = unescape(HTML_TAG_PATTERN.sub(" ", raw_html_text))
    return CONSECUTIVE_WHITESPACE_PATTERN.sub(" ", plain_text).strip()


def strip_markdown_links(raw_text: str) -> str:
    """将正文中的 `[锚文本](https://...)` 还原为锚文本，避免紧凑摘要被长 URL 占满字数。"""
    return MARKDOWN_LINK_PATTERN.sub(r"\1", raw_text)


class SourceEntry(BaseModel):
    """对应 config/sources.json 中的单条信息源配置。"""

    id: str
    name: str
    type: SourceKind
    enabled: bool = True
    tags: list[str] = Field(default_factory=list)
    params: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def validate_id(cls, raw_value: str) -> str:
        """统一将源 ID 转为小写并校验格式合法性。"""
        normalized_id = raw_value.strip().lower()
        if not VALID_SOURCE_ID_PATTERN.fullmatch(normalized_id):
            raise ValueError(
                f"Invalid source id {raw_value!r}: must match ^[a-z0-9][a-z0-9_-]{{0,63}}$"
            )
        return normalized_id

    @field_validator("tags")
    @classmethod
    def normalize_tags(cls, raw_tags: list[str]) -> list[str]:
        """清理标签空白、统一小写并按原有顺序去重。"""
        seen_tags: set[str] = set()
        normalized_tags: list[str] = []
        for raw_tag in raw_tags:
            cleaned_tag = raw_tag.strip().lower()
            if cleaned_tag and cleaned_tag not in seen_tags:
                seen_tags.add(cleaned_tag)
                normalized_tags.append(cleaned_tag)
        return normalized_tags


class SourcesFile(BaseModel):
    """对应 config/sources.json 的完整文件结构。"""

    version: int = 1
    default_hours: int = Field(default=24, gt=0)
    sources: list[SourceEntry] = Field(default_factory=list)


class FilterSpec(BaseModel):
    """纯代码级、确定性的过滤、排序与分页规则（不调用任何大模型）。"""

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
    """对应 config/presets.json 中单个可复用专题预设（方向快捷方式）。"""

    description: str = ""
    hours: Optional[int] = Field(default=None, gt=0)
    sources: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    exclude_sources: list[str] = Field(default_factory=list)
    search_query: Optional[str] = None
    search_engines: list[SearchEngineKind] = Field(default_factory=list)
    default_filter: FilterSpec = Field(default_factory=FilterSpec)


class PresetsFile(BaseModel):
    """对应 config/presets.json 的完整文件结构。"""

    version: int = 1
    presets: dict[str, PresetSpec] = Field(default_factory=dict)


class FetchRequest(BaseModel):
    """单次动态抓取与初筛请求。

    所有字段仅对当前这一次运行生效，绝不会改写磁盘上的 config/ 配置文件。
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
    """标准化后的单条社区评论（如 Hacker News 评论）。"""

    author: Optional[str] = None
    text: str
    score: Optional[int] = None
    replies: Optional[int] = None


class CompactItem(BaseModel):
    """省 Token 的紧凑目录条目，用于让 AI 先快速浏览筛选，再决定拉哪几篇全文。"""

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
    x_link_count: int = 0
    seen: bool = False
    snippet: str = ""


class NormalizedItem(BaseModel):
    """本地快照中保存的完整标准化内容条目（包含正文与评论）。"""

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
        """将完整条目裁剪为紧凑目录项，仅保留不超过指定字数的纯文本摘要。"""
        plain_text = strip_html(self.content)
        # 摘要展示时去掉 Markdown 链接里的长 URL，把宝贵的 200 字留给可读正文（完整正文仍保留原链接）
        readable_preview = CONSECUTIVE_WHITESPACE_PATTERN.sub(
            " ",
            strip_markdown_links(plain_text),
        ).strip()
        if len(readable_preview) > snippet_chars:
            snippet = readable_preview[: max(0, snippet_chars - 1)].rstrip() + "…"
        else:
            snippet = readable_preview

        embedded_x_links = self.metadata.get("x_links")
        x_link_count = len(embedded_x_links) if isinstance(embedded_x_links, list) else 0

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
            has_content=bool(plain_text),
            content_chars=len(plain_text),
            x_link_count=x_link_count,
            seen=seen,
            snippet=snippet,
        )


class SourceOutcomeSummary(BaseModel):
    """单个数据源渠道在本次抓取中的执行诊断摘要。"""

    source: str
    status: str
    item_count: int
    error: Optional[str] = None
    failures: dict[str, str] = Field(default_factory=dict)


class RunMeta(BaseModel):
    """每次抓取任务落盘保存的元信息（记录时间窗、来源范围与去重统计）。"""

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
