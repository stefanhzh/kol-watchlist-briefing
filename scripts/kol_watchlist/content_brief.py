#!/usr/bin/env python3
"""Generate useful, skimmable content briefs from available KOL material."""

from __future__ import annotations

import re
from typing import Iterable

from .models import WatchItem
from .utils import clean_text


NOISE_PATTERNS = [
    r"欢迎.*?(订阅|关注|点赞|转发)",
    r"点击.*?(链接|阅读原文)",
    r"https?://\S+",
    r"商务合作[:：].*",
    r"加入会员.*",
    r"收听方式[:：].*",
]

SIGNAL_PATTERN = re.compile(
    r"(核心|重点|结论|原因|变化|影响|风险|机会|问题|争议|意味着|为什么|怎么|如何|不是|而是|"
    r"因为|所以|但是|不过|第一|第二|第三|最后|本期|这期|聊到|讨论|提到|认为|显示|案例|时间轴)"
)


def enrich_items_with_content_briefs(items: Iterable[WatchItem]) -> None:
    for item in items:
        item.content_brief = build_content_brief(item)


def build_content_brief(item: WatchItem, *, max_chars: int = 760) -> str:
    material = _best_material(item)
    material_name = _material_name(item)
    title = clean_text(item.title)
    if not material:
        return _truncate(
            f"核心看点：这条更新目前只抓到了标题《{title}》。还缺正文或 transcript，无法可靠判断具体论点。",
            max_chars,
        )

    cleaned = _clean_material(material)
    timeline_points = _timeline_points(cleaned)
    candidates = timeline_points or _split_units(cleaned)
    selected = _select_units(candidates, title=title, limit=4)
    if not selected:
        selected = _fallback_units(cleaned)

    topic = _topic_phrase(title)
    material_hint = f"已抓到{material_name}" if material_name else "已抓到可读材料"
    bullets = [f"- {unit}" for unit in selected[:4]]
    brief = "\n".join(
        [
            f"核心看点：这条内容主要围绕「{topic}」，{material_hint}。",
            "你不点开大致可以先知道：",
            *bullets,
        ]
    )
    return _truncate(brief, max_chars)


def _best_material(item: WatchItem) -> str:
    for value in [item.transcript_text, item.enriched_text, item.text, item.comments_summary]:
        text = clean_text(value)
        if text:
            return text
    return ""


def _material_name(item: WatchItem) -> str:
    if item.transcript_text:
        return "字幕/transcript"
    if item.platform == "we_mp_rss" and item.enriched_text:
        return "微信正文"
    if item.platform == "xiaoyuzhou" and item.enriched_text:
        return "小宇宙 shownotes"
    if item.enriched_text:
        return "正文材料"
    if item.text:
        return "简介"
    return ""


def _clean_material(value: str) -> str:
    text = clean_text(value)
    for pattern in NOISE_PATTERNS:
        text = re.sub(pattern, " ", text, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", text).strip()


def _timeline_points(value: str) -> list[str]:
    pattern = re.compile(r"((?:\d{1,2}:)?\d{1,2}:\d{2}\s+[^。！？\n]{8,90})")
    points = [clean_text(match.group(1)) for match in pattern.finditer(value)]
    return _dedupe(points)[:12]


def _split_units(value: str) -> list[str]:
    chunks = re.split(r"(?<=[。！？；;])\s*|(?<=\.)\s+", value)
    units = [clean_text(chunk) for chunk in chunks if len(clean_text(chunk)) >= 18]
    if len(units) <= 2 and len(value) > 160:
        units = _rolling_chunks(value, size=150, overlap=35, limit=16)
    return units


def _rolling_chunks(value: str, *, size: int, overlap: int, limit: int) -> list[str]:
    chunks: list[str] = []
    step = max(40, size - overlap)
    for index in range(0, min(len(value), size * limit), step):
        chunk = clean_text(value[index : index + size])
        if len(chunk) >= 40:
            chunks.append(chunk)
    return chunks


def _select_units(units: list[str], *, title: str, limit: int) -> list[str]:
    title_terms = _title_terms(title)
    scored: list[tuple[int, int, str]] = []
    for index, unit in enumerate(units):
        score = 0
        for term in title_terms:
            if term and term in unit:
                score += 4
        if SIGNAL_PATTERN.search(unit):
            score += 3
        if re.search(r"\d", unit):
            score += 1
        if 35 <= len(unit) <= 180:
            score += 2
        if len(unit) > 260:
            score -= 2
        scored.append((score, -index, unit))
    picked = sorted(scored, reverse=True)[: max(limit, 1)]
    ordered = sorted(picked, key=lambda row: -row[1])
    return _dedupe([_trim_unit(row[2]) for row in ordered if row[0] > 0])[:limit]


def _fallback_units(value: str) -> list[str]:
    return [_trim_unit(unit) for unit in _rolling_chunks(value, size=130, overlap=0, limit=3)]


def _title_terms(title: str) -> list[str]:
    terms = re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z][A-Za-z0-9_-]{2,}|\d{2,}", title)
    stop = {"正片", "最新", "本期", "视频", "播客", "更新"}
    return [term for term in terms if term not in stop and len(term) >= 2][:16]


def _topic_phrase(title: str) -> str:
    title = clean_text(title)
    if len(title) <= 42:
        return title
    parts = re.split(r"[｜|:：,，。！？]", title)
    candidate = clean_text(parts[0])
    if 8 <= len(candidate) <= 42:
        return candidate
    return title[:42].rstrip() + "..."


def _trim_unit(value: str, limit: int = 180) -> str:
    text = clean_text(value)
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _dedupe(values: list[str]) -> list[str]:
    output: list[str] = []
    seen: set[str] = set()
    for value in values:
        key = value[:80]
        if key in seen:
            continue
        seen.add(key)
        output.append(value)
    return output


def _truncate(value: str, max_chars: int) -> str:
    text = str(value or "").strip()
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 3].rstrip() + "..."
